import logging

from sqlalchemy import select

from src.database import engine
from src.domain.inputs import Payload
from src.domain.ledger import RouteCharge
from src.encoding import canonical
from src.models import runs
from src.repositories import ledger
from src.repositories.runs import batch_terms_for_run, claim_next, finish
from src.services.evidence import compute_batch


logger = logging.getLogger(__name__)


def execute_next() -> bool:
    claimed = claim_next()
    if claimed is None:
        return False
    run_id, claim, actor, payload = claimed
    terms = batch_terms_for_run(run_id)
    try:
        evidence = compute_batch(Payload.model_validate(_records(payload)), terms, engine)
        canonical(evidence)
    except Exception:
        logger.exception("Domain calculation failed for run %s", run_id)
        finish(run_id, claim, actor, error="Business calculation failed. See worker logs.")
    else:
        # 差异单实扣与证据写入同一事务；租约已失效时整体放弃，占款保持原状。
        if not finish(run_id, claim, actor, evidence=evidence,
                      on_success=lambda connection, rid: _settle(connection, rid, actor, evidence)):
            logger.warning("Ignoring result for expired claim on %s", run_id)
    return True


def _records(payload: dict) -> dict:
    """核销只看护箱单与账单；承运方条款单独处理，不进入分组集。"""
    return {key: value for key, value in payload.items() if key in {"packages", "invoice_lines"}}


def _settle(connection, run_id: str, actor: str, evidence: dict) -> None:
    group = evidence.get("ledger") or {}
    charges = [
        RouteCharge(route=item["route"], expected_cents=item["expected_cents"])
        for item in group.get("route_charges", [])
    ]
    batch_id = connection.execute(
        select(runs.c.input_id).where(runs.c.id == run_id)
    ).scalar_one()
    ledger.settle_batch(connection, batch_id, run_id, charges, actor)
