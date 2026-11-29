from sqlalchemy import select

from src.constants import Action
from src.database import engine
from src.domain.inputs import BatchTerms
from src.domain.charges import expected_cents_for_payload
from src.encoding import checksum, new_id, now_ms
from src.models import inputs
from src.repositories.audit import record
from src.repositories import ledger


def create_batch(label: str, payload: dict, owner: str, terms: BatchTerms | None = None):
    terms = terms or BatchTerms()
    snapshot = dict(payload)
    snapshot["terms"] = terms.model_dump(mode="json")
    row = {
        "id": new_id(), "label": label, "owner": owner, "payload": snapshot,
        "checksum": checksum(snapshot), "is_demo": False, "created_at_ms": now_ms(),
    }
    with engine.begin() as connection:
        connection.execute(inputs.insert().values(**row))
        record(connection, owner, Action.NEW_INPUT, row["id"])
        if terms.prepayment_cents is not None:
            ledger.add_prepayment(connection, terms.carrier, terms.prepayment_cents, owner)
        ceiling = _ceiling_cents(payload, terms)
        hold = ledger.hold_for_batch(connection, row["id"], terms.carrier, ceiling, owner)
    row["terms"] = terms.model_dump(mode="json")
    row["hold"] = hold
    return row


def _ceiling_cents(payload: dict, terms: BatchTerms) -> int:
    """本批申报的抵扣上限：显式金额优先，否则按核定费用（基础箱费 + 保全附加费）百分比。"""
    from src.domain.ledger import requested_ceiling

    checkable = expected_cents_for_payload(payload)
    return requested_ceiling(checkable, terms.offset_requested_cents, terms.offset_percent)


def read_batch(batch_id: str):
    with engine.connect() as connection:
        row = connection.execute(select(inputs).where(inputs.c.id == batch_id)).mappings().first()
        if row is None:
            return None
        value = dict(row)
        value["hold"] = ledger.read_hold(connection, batch_id)
        value["deduction"] = ledger.read_deduction(connection, batch_id)
        return value


def list_batches(limit: int, offset: int):
    columns = [column for column in inputs.c if column.name != "payload"]
    query = select(*columns).order_by(inputs.c.created_at_ms.desc(), inputs.c.id.desc())
    with engine.connect() as connection:
        return [dict(row) for row in connection.execute(query.limit(limit).offset(offset)).mappings()]
