from src.domain.engine import compute
from src.domain.ledger import RouteCharge, requested_ceiling
from src.encoding import canonical


def compute_batch(payload, terms, db) -> dict:
    """核销并把差异单所需的路由费用附在证据上。"""
    evidence = compute(payload, db)
    charges = [
        RouteCharge(route=group["route"], expected_cents=group["expected_cents"])
        for group in evidence["groups"] if group["level"] == "route"
    ]
    checkable = sum(charge.expected_cents for charge in charges)
    evidence["ledger"] = {
        "carrier": terms.carrier,
        "requested_cents": requested_ceiling(
            checkable, terms.offset_requested_cents, terms.offset_percent,
        ),
        "checkable_cents": checkable,
        "route_charges": [
            {"route": charge.route, "expected_cents": charge.expected_cents}
            for charge in charges
        ],
    }
    return evidence


def make_export(profile: dict, run: dict) -> str:
    return canonical({
        "project": profile["project"], "direction": profile["direction"],
        "run_id": run["id"], "input_id": run["input_id"], "checksum": run["checksum"],
        "evidence": run["evidence"],
        "deduction": run.get("deduction"),
    })
