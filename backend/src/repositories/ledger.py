"""承运方预付款账务：占款、退回、实扣与查询。

所有写操作都在调用方给的连接/事务里执行；同一承运方的账户行用
``SELECT ... FOR UPDATE`` 锁住，因此并发受理会串行化，占款合计不会超过
可用余额。账户恒等式 ``balance = paid - deducted - held`` 在每次写后仍成立。
"""
from sqlalchemy import Connection, select

from src.constants import Action, HoldStatus
from src.database import engine
from src.domain.ledger import DeductionAllocation, as_int_cents, allocate_deduction, clamp_request
from src.encoding import new_id, now_ms
from src.models import (
    carrier_accounts, ledger_deduction_lines, ledger_deductions, ledger_holds, prepayments,
)
from src.repositories.audit import record


_ACCOUNT = carrier_accounts


def _lock_account(connection: Connection, carrier: str) -> dict | None:
    row = connection.execute(
        select(_ACCOUNT).where(_ACCOUNT.c.carrier == carrier).with_for_update()
    ).mappings().first()
    return dict(row) if row else None


def _ensure_account(connection: Connection, carrier: str) -> dict:
    """取账户行并加行锁；不存在则先插入。

    并发首次建账用 ``ON CONFLICT DO NOTHING`` 兜底：第二个事务插入被忽略，
    再回读时能拿到对方已提交的行，随后 ``FOR UPDATE`` 会等待它。
    """
    account = _lock_account(connection, carrier)
    if account is None:
        _insert_account(connection, carrier)
        account = _lock_account(connection, carrier)
    return account


def _insert_account(connection: Connection, carrier: str) -> None:
    from src.repositories.seed import insert_if_missing

    insert_if_missing(connection, _ACCOUNT, {
        "carrier": carrier, "paid_cents": 0, "deducted_cents": 0, "held_cents": 0,
        "balance_cents": 0, "updated_at_ms": now_ms(),
    }, "carrier")


def add_prepayment(connection: Connection, carrier: str, amount_cents: int, actor: str) -> dict:
    """登记一笔预付款，余额累加。返回承运方账户快照。"""
    if as_int_cents(amount_cents) <= 0:
        raise ValueError("预付款金额必须大于零")
    account = _ensure_account(connection, carrier)
    now = now_ms()
    connection.execute(_ACCOUNT.update().where(_ACCOUNT.c.carrier == carrier).values(
        paid_cents=account["paid_cents"] + amount_cents,
        balance_cents=account["balance_cents"] + amount_cents,
        updated_at_ms=now,
    ))
    payment_id = new_id()
    connection.execute(prepayments.insert().values(
        id=payment_id, carrier=carrier, amount_cents=amount_cents,
        actor=actor, created_at_ms=now,
    ))
    record(connection, actor, Action.PREPAYMENT, payment_id)
    return _snapshot(connection, carrier)


def _snapshot(connection: Connection, carrier: str) -> dict:
    account = _lock_account(connection, carrier)
    return {
        "carrier": account["carrier"],
        "paid_cents": account["paid_cents"],
        "deducted_cents": account["deducted_cents"],
        "held_cents": account["held_cents"],
        "available_cents": account["balance_cents"],
    }


def hold_for_batch(
    connection: Connection, batch_id: str, carrier: str | None, requested_cents: int, actor: str,
) -> dict | None:
    """受理批次时占款。幂等：同一批次已有占款记录则原样返回，不重复占。

    ``requested_cents`` 为本批申报的抵扣上限；余额不足时照剩余占。
    """
    existing = connection.execute(
        select(ledger_holds).where(ledger_holds.c.batch_id == batch_id)
    ).mappings().first()
    if existing is not None:
        return _hold_reply(existing, _snapshot(connection, existing["carrier"]))

    if carrier is None:
        return None

    account = _ensure_account(connection, carrier)
    held = clamp_request(requested_cents, account["balance_cents"])
    now = now_ms()
    connection.execute(_ACCOUNT.update().where(_ACCOUNT.c.carrier == carrier).values(
        held_cents=account["held_cents"] + held,
        balance_cents=account["balance_cents"] - held,
        updated_at_ms=now,
    ))
    connection.execute(ledger_holds.insert().values(
        batch_id=batch_id, carrier=carrier, requested_cents=requested_cents,
        held_cents=held, status=HoldStatus.HELD, created_at_ms=now,
    ))
    record(connection, actor, Action.HOLD, batch_id)
    return _hold_reply({"batch_id": batch_id, "carrier": carrier,
                        "requested_cents": requested_cents, "held_cents": held,
                        "status": HoldStatus.HELD}, _snapshot(connection, carrier))


def _hold_reply(hold: dict, account: dict) -> dict:
    return {
        "batch_id": hold["batch_id"],
        "carrier": hold["carrier"],
        "requested_cents": hold["requested_cents"],
        "held_cents": hold["held_cents"],
        "status": str(hold["status"]),
        "account": account,
    }


def read_hold(connection: Connection, batch_id: str, for_update: bool = False) -> dict | None:
    query = select(ledger_holds).where(ledger_holds.c.batch_id == batch_id)
    if for_update:
        query = query.with_for_update()
    row = connection.execute(query).mappings().first()
    return dict(row) if row else None


def _release_hold(connection: Connection, hold: dict, actor: str) -> int:
    account = _lock_account(connection, hold["carrier"])
    now = now_ms()
    connection.execute(_ACCOUNT.update().where(_ACCOUNT.c.carrier == hold["carrier"]).values(
        held_cents=account["held_cents"] - hold["held_cents"],
        balance_cents=account["balance_cents"] + hold["held_cents"],
        updated_at_ms=now,
    ))
    connection.execute(ledger_holds.update().where(
        ledger_holds.c.batch_id == hold["batch_id"]
    ).values(status=HoldStatus.RELEASED, settled_at_ms=now))
    record(connection, actor, Action.RELEASE, hold["batch_id"])
    return hold["held_cents"]


def release_batch(connection: Connection, batch_id: str, actor: str) -> int:
    """核销最终失败时退回全部占款。已实扣或已退回的批次不再动账。"""
    hold = read_hold(connection, batch_id, for_update=True)
    if hold is None or hold["status"] != HoldStatus.HELD:
        return 0
    return _release_hold(connection, hold, actor)


def settle_batch(
    connection: Connection, batch_id: str, run_id: str, charges: list, actor: str,
) -> dict | None:
    """出差异单时实扣，并退回剩余占款。

    实扣 = min(占款, 全批核定费用合计)，再按线路核定费用从高到低
    （同额按线路号从小到大）分摊；占款未用尽的部分退回可用余额。
    幂等：该批次已经实扣过则直接返回既有结果，重试不会再次扣款。
    """
    existing = connection.execute(
        select(ledger_deductions).where(ledger_deductions.c.batch_id == batch_id)
    ).mappings().first()
    if existing is not None:
        return _deduction_reply(connection, dict(existing))

    hold = read_hold(connection, batch_id, for_update=True)
    if hold is None or hold["status"] != HoldStatus.HELD:
        return None

    account = _lock_account(connection, hold["carrier"])
    held = hold["held_cents"]
    allocation = allocate_deduction(charges, held)
    applied = allocation.deduction_cents
    refunded = held - applied
    now = now_ms()
    connection.execute(_ACCOUNT.update().where(_ACCOUNT.c.carrier == hold["carrier"]).values(
        held_cents=account["held_cents"] - held,
        deducted_cents=account["deducted_cents"] + applied,
        balance_cents=account["balance_cents"] + refunded,
        updated_at_ms=now,
    ))
    connection.execute(ledger_deductions.insert().values(
        batch_id=batch_id, run_id=run_id, carrier=hold["carrier"],
        held_cents=held, deducted_cents=applied, refunded_cents=refunded, created_at_ms=now,
    ))
    _write_lines(connection, batch_id, allocation, applied)
    connection.execute(ledger_holds.update().where(
        ledger_holds.c.batch_id == batch_id
    ).values(status=HoldStatus.DEDUCTED, settled_at_ms=now))
    record(connection, actor, Action.DEDUCT, batch_id)
    row = connection.execute(
        select(ledger_deductions).where(ledger_deductions.c.batch_id == batch_id)
    ).mappings().first()
    return _deduction_reply(connection, dict(row))


def _write_lines(connection: Connection, batch_id: str, allocation: DeductionAllocation, applied: int) -> None:
    """线路分摊必须与本批实扣一致：逐线路截断后重新分摊，差额落在末尾线路。"""
    if applied == 0:
        return
    remaining = applied
    rows = []
    lines = list(allocation.lines)
    for index, line in enumerate(lines):
        last = index == len(lines) - 1
        taken = remaining if last else min(line.deducted_cents, remaining)
        remaining -= taken
        if taken == 0:
            continue
        rows.append({
            "batch_id": batch_id, "route": line.route, "seq": index + 1,
            "expected_cents": line.expected_cents, "deducted_cents": taken,
        })
    if remaining:
        raise AssertionError("线路分摊合计必须等于本批实扣")
    if rows:
        connection.execute(ledger_deduction_lines.insert(), rows)


def _deduction_reply(connection: Connection, deduction: dict) -> dict:
    lines = connection.execute(
        select(ledger_deduction_lines).where(
            ledger_deduction_lines.c.batch_id == deduction["batch_id"]
        ).order_by(ledger_deduction_lines.c.seq)
    ).mappings()
    return {
        "batch_id": deduction["batch_id"],
        "run_id": deduction["run_id"],
        "carrier": deduction["carrier"],
        "held_cents": deduction["held_cents"],
        "deducted_cents": deduction["deducted_cents"],
        "refunded_cents": deduction["refunded_cents"],
        "lines": [dict(line) for line in lines],
    }


def read_deduction(connection: Connection, batch_id: str) -> dict | None:
    row = connection.execute(
        select(ledger_deductions).where(ledger_deductions.c.batch_id == batch_id)
    ).mappings().first()
    return _deduction_reply(connection, dict(row)) if row else None


def read_account(carrier: str | None = None) -> dict | list[dict]:
    with engine.connect() as connection:
        if carrier is not None:
            return _account_dict_of(connection, carrier)
        rows = connection.execute(select(_ACCOUNT).order_by(_ACCOUNT.c.carrier)).mappings()
        return [_account_dict(dict(row)) for row in rows]


def _account_dict_of(connection: Connection, carrier: str) -> dict | None:
    row = connection.execute(select(_ACCOUNT).where(_ACCOUNT.c.carrier == carrier)).mappings().first()
    return _account_dict(dict(row)) if row else None


def _account_dict(row: dict) -> dict:
    return {
        "carrier": row["carrier"],
        "paid_cents": row["paid_cents"],
        "deducted_cents": row["deducted_cents"],
        "held_cents": row["held_cents"],
        "available_cents": row["balance_cents"],
    }
