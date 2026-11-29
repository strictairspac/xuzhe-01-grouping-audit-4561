from sqlalchemy import and_, or_, select

from src.constants import Action, LEASE_MS, MAX_ATTEMPTS, Status
from src.database import engine
from src.encoding import checksum, new_id, now_ms
from src.models import inputs, results, runs
from src.repositories.audit import record


public = [column for column in runs.c if column.name not in {"claim", "lease_at_ms"}]


def enqueue(batch_id: str, actor: str):
    row = {
        "id": new_id(), "input_id": batch_id, "actor": actor,
        "status": Status.QUEUED, "attempts": 0, "created_at_ms": now_ms(),
    }
    with engine.begin() as connection:
        connection.execute(runs.insert().values(**row))
        record(connection, actor, Action.QUEUE, row["id"])
    return row


def claim_next():
    with engine.begin() as connection:
        now = now_ms()
        claimable = or_(
            runs.c.status == Status.QUEUED,
            and_(runs.c.status == Status.RUNNING, runs.c.lease_at_ms <= now),
        )
        query = select(runs).where(claimable).order_by(runs.c.created_at_ms, runs.c.id)
        row = connection.execute(query.limit(1).with_for_update(skip_locked=True)).mappings().first()
        if row is None:
            return None
        if row["attempts"] >= MAX_ATTEMPTS:
            from src.repositories import ledger

            connection.execute(runs.update().where(runs.c.id == row["id"]).values(
                status=Status.FAILED, finished_at_ms=now, claim=None, lease_at_ms=None,
                error="Execution lease expired repeatedly",
            ))
            ledger.release_batch(connection, row["input_id"], row["actor"])
            record(connection, row["actor"], Action.COMPLETE, row["id"])
            return None
        claim = new_id()
        connection.execute(runs.update().where(runs.c.id == row["id"]).values(
            status=Status.RUNNING, attempts=row["attempts"] + 1, claim=claim, lease_at_ms=now + LEASE_MS,
        ))
        payload = connection.execute(select(inputs.c.payload).where(inputs.c.id == row["input_id"])).scalar_one()
        return row["id"], claim, row["actor"], payload


def finish(run_id: str, claim: str, actor: str, evidence=None, error=None, on_success=None) -> bool:
    """落账。成功时在同一事务内先执行 ``on_success``（差异单实扣），再写证据。

    证据与实扣同成同败：占款只会在证据落库的同一事务里被实扣或退回，
    重试也不会重复扣款（账务按批次幂等）。
    """
    with engine.begin() as connection:
        statement = runs.update().where(
            runs.c.id == run_id, runs.c.claim == claim, runs.c.status == Status.RUNNING,
        ).values(
            status=Status.FAILED if error else Status.SUCCEEDED, finished_at_ms=now_ms(),
            claim=None, lease_at_ms=None, error=error,
        )
        if connection.execute(statement).rowcount != 1:
            return False
        if error is None:
            if on_success is not None:
                on_success(connection, run_id)
            connection.execute(results.insert().values(
                run_id=run_id, checksum=checksum(evidence), evidence=evidence,
            ))
        else:
            from src.repositories import ledger

            batch_id = connection.execute(
                select(runs.c.input_id).where(runs.c.id == run_id)
            ).scalar_one()
            ledger.release_batch(connection, batch_id, actor)
        record(connection, actor, Action.COMPLETE, run_id)
        return True


def get_run(run_id: str):
    query = select(*public, results.c.evidence, results.c.checksum).select_from(
        runs.outerjoin(results, runs.c.id == results.c.run_id)
    ).where(runs.c.id == run_id)
    with engine.connect() as connection:
        row = connection.execute(query).mappings().first()
        if row is None:
            return None
        return batch_run_detail(connection, dict(row))


def batch_run_detail(connection, run: dict) -> dict:
    from src.repositories import ledger

    run["hold"] = ledger.read_hold(connection, run["input_id"])
    run["deduction"] = ledger.read_deduction(connection, run["input_id"])
    return run


def batch_terms_for_run(run_id: str) -> "BatchTerms":
    from src.domain.inputs import BatchTerms

    with engine.connect() as connection:
        payload = connection.execute(
            select(inputs.c.payload).select_from(
                runs.join(inputs, runs.c.input_id == inputs.c.id)
            ).where(runs.c.id == run_id)
        ).scalar_one()
    terms = (payload or {}).get("terms") or {}
    return BatchTerms.model_validate(terms) if terms else BatchTerms()


def list_runs(limit: int, offset: int):
    results_query = select(*public).order_by(runs.c.created_at_ms.desc(), runs.c.id.desc())
    with engine.connect() as connection:
        return [dict(row) for row in connection.execute(results_query.limit(limit).offset(offset)).mappings()]
