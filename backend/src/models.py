from sqlalchemy import (
    JSON, CheckConstraint, BigInteger, Boolean, Column, ForeignKey, Index, Integer, MetaData,
    String, Table, Text,
)


metadata = MetaData()
users = Table(
    "users", metadata,
    Column("email", String(160), primary_key=True),
    Column("role", String(16), nullable=False),
    Column("password_hash", String(256), nullable=False),
)
inputs = Table(
    "input_batches", metadata,
    Column("id", String(36), primary_key=True),
    Column("label", String(100), nullable=False),
    Column("owner", String(160), ForeignKey("users.email"), nullable=False),
    Column("checksum", String(64), nullable=False),
    Column("payload", JSON, nullable=False),
    Column("is_demo", Boolean, nullable=False),
    Column("created_at_ms", BigInteger, nullable=False),
)
runs = Table(
    "runs", metadata,
    Column("id", String(36), primary_key=True),
    Column("input_id", String(36), ForeignKey("input_batches.id"), nullable=False),
    Column("actor", String(160), ForeignKey("users.email"), nullable=False),
    Column("status", String(16), nullable=False),
    Column("created_at_ms", BigInteger, nullable=False),
    Column("finished_at_ms", BigInteger),
    Column("attempts", Integer, nullable=False),
    Column("claim", String(36)),
    Column("lease_at_ms", BigInteger),
    Column("error", Text),
    Index("runs_claim_order", "status", "created_at_ms"),
)
results = Table(
    "run_evidence", metadata,
    Column("run_id", String(36), ForeignKey("runs.id"), primary_key=True),
    Column("checksum", String(64), nullable=False),
    Column("evidence", JSON, nullable=False),
)
audits = Table(
    "audit_events", metadata,
    Column("id", String(36), primary_key=True),
    Column("actor", String(160), ForeignKey("users.email"), nullable=False),
    Column("action", String(24), nullable=False),
    Column("subject", String(36), nullable=False),
    Column("created_at_ms", BigInteger, nullable=False),
    Index("audit_created", "created_at_ms"),
)
carrier_accounts = Table(
    "carrier_accounts", metadata,
    Column("carrier", String(40), primary_key=True),
    # 恒等式：balance_cents == paid_cents - deducted_cents - held_cents
    Column("paid_cents", BigInteger, nullable=False),
    Column("deducted_cents", BigInteger, nullable=False),
    Column("held_cents", BigInteger, nullable=False),
    Column("balance_cents", BigInteger, nullable=False),
    Column("updated_at_ms", BigInteger, nullable=False),
    CheckConstraint(
        "balance_cents = paid_cents - deducted_cents - held_cents",
        name="carrier_accounts_balance_identity",
    ),
    CheckConstraint(
        "balance_cents >= 0 AND held_cents >= 0 AND deducted_cents >= 0 AND paid_cents >= 0",
        name="carrier_accounts_nonnegative",
    ),
)
prepayments = Table(
    "prepayments", metadata,
    Column("id", String(36), primary_key=True),
    Column("carrier", String(40), ForeignKey("carrier_accounts.carrier"), nullable=False),
    Column("amount_cents", BigInteger, nullable=False),
    Column("actor", String(160), ForeignKey("users.email"), nullable=False),
    Column("created_at_ms", BigInteger, nullable=False),
    Index("prepayments_carrier", "carrier", "created_at_ms"),
)
ledger_holds = Table(
    "ledger_holds", metadata,
    Column("batch_id", String(36), ForeignKey("input_batches.id"), primary_key=True),
    Column("carrier", String(40), ForeignKey("carrier_accounts.carrier"), nullable=False),
    Column("requested_cents", BigInteger, nullable=False),
    Column("held_cents", BigInteger, nullable=False),
    Column("status", String(16), nullable=False),
    Column("created_at_ms", BigInteger, nullable=False),
    Column("settled_at_ms", BigInteger),
    Index("ledger_holds_carrier_status", "carrier", "status"),
    CheckConstraint("held_cents >= 0 AND held_cents <= requested_cents",
                    name="ledger_holds_within_request"),
)
ledger_deductions = Table(
    "ledger_deductions", metadata,
    Column("batch_id", String(36), ForeignKey("input_batches.id"), primary_key=True),
    Column("run_id", String(36), ForeignKey("runs.id"), nullable=False),
    Column("carrier", String(40), ForeignKey("carrier_accounts.carrier"), nullable=False),
    Column("held_cents", BigInteger, nullable=False),
    Column("deducted_cents", BigInteger, nullable=False),
    Column("refunded_cents", BigInteger, nullable=False),
    Column("created_at_ms", BigInteger, nullable=False),
    Index("ledger_deductions_carrier", "carrier", "created_at_ms"),
    CheckConstraint("deducted_cents + refunded_cents = held_cents",
                    name="ledger_deductions_settles_hold"),
)
ledger_deduction_lines = Table(
    "ledger_deduction_lines", metadata,
    Column("batch_id", String(36), ForeignKey("ledger_deductions.batch_id"), primary_key=True),
    Column("route", String(40), primary_key=True),
    Column("seq", Integer, nullable=False),
    Column("expected_cents", BigInteger, nullable=False),
    Column("deducted_cents", BigInteger, nullable=False),
    Index("ledger_lines_batch", "batch_id", "seq"),
)
