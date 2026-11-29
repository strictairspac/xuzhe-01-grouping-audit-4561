from sqlalchemy import Connection, text

from .inputs import Payload


CARE_RATES = {"dry": 0, "humidity": 250, "shock": 400}


def install_charge_inputs(connection: Connection, payload: Payload) -> None:
    connection.execute(text("""
        CREATE TEMP TABLE audit_packages (
            package_id text PRIMARY KEY, route text NOT NULL, care text,
            crates integer NOT NULL, base_cents_per_crate integer NOT NULL,
            controlled_minutes integer NOT NULL
        ) ON COMMIT DROP
    """))
    connection.execute(text("""
        CREATE TEMP TABLE audit_invoice_lines (
            line_id text PRIMARY KEY, route text NOT NULL, care text, billed_cents bigint NOT NULL
        ) ON COMMIT DROP
    """))
    connection.execute(text("""
        CREATE TEMP TABLE audit_care_rates (
            care text PRIMARY KEY, cents_per_period integer NOT NULL
        ) ON COMMIT DROP
    """))
    connection.execute(
        text("INSERT INTO audit_care_rates VALUES (:care, :cents)"),
        [{"care": care, "cents": cents} for care, cents in CARE_RATES.items()],
    )
    if payload.packages:
        connection.execute(text("""
            INSERT INTO audit_packages VALUES
            (:package_id, :route, :care, :crates, :base_cents_per_crate, :controlled_minutes)
        """), [package.model_dump() for package in payload.packages])
    if payload.invoice_lines:
        connection.execute(text("""
            INSERT INTO audit_invoice_lines VALUES (:line_id, :route, :care, :billed_cents)
        """), [line.model_dump() for line in payload.invoice_lines])


def expected_cents_for_payload(payload: dict) -> int:
    """按现存费率计算整批核定费用（基础箱费 + 保全附加费），供申报上限使用。"""
    from src.domain.inputs import Payload

    parsed = Payload.model_validate(payload)
    total = 0
    for package in parsed.packages:
        periods = (package.controlled_minutes + 29) // 30
        total += package.crates * (
            package.base_cents_per_crate + periods * CARE_RATES.get(package.care, 0)
        )
    return total
