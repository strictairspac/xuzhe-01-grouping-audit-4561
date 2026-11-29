from enum import StrEnum


class Role(StrEnum):
    ADMIN = "admin"
    OPERATOR = "operator"
    VIEWER = "viewer"


class Status(StrEnum):
    QUEUED = "queued"
    RUNNING = "running"
    SUCCEEDED = "succeeded"
    FAILED = "failed"


class Action(StrEnum):
    NEW_INPUT = "input.created"
    QUEUE = "run.queued"
    COMPLETE = "run.finished"
    PREPAYMENT = "prepayment.paid"
    HOLD = "prepayment.held"
    DEDUCT = "prepayment.deducted"
    RELEASE = "prepayment.released"


class HoldStatus(StrEnum):
    HELD = "held"          # 受理占款，核销（或重试）进行中
    DEDUCTED = "deducted"  # 出台账实扣
    RELEASED = "released"  # 核销最终失败，全部退回


WRITERS = frozenset({Role.ADMIN, Role.OPERATOR})
LEASE_MS = 60_000
MAX_ATTEMPTS = 3
