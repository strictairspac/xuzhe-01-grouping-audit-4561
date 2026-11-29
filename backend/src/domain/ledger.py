"""承运方预付款的占款、退回与实扣规则。

金额单位均为人民币分，所有运算只使用整数，保证账实相符。

规则摘要：
- 同一承运方的预付款可抵后续批次的护箱费。
- 每批受理时报抵扣上限，回告本批占款金额；余额不足照剩余占。
- 并发受理由数据库行锁串行化，合计占款不超过可用余额。
- 核销中断期间占款仍然有效，其他批只能动用剩余余额；
  中断批恢复时沿用原占款，不重复占款。
- 核销最终失败（重试耗尽或业务失败）退回全部占款。
- 出差异单时才实扣：按线路核定费用从高到低、同额按线路号从小到大抵扣。
- 剩余占款退回可用余额；重试不重复扣款（按 run 幂等）。
- 差异单上各线路抵扣合计等于本批实扣。
"""
from dataclasses import dataclass
from decimal import Decimal, ROUND_HALF_UP


@dataclass(frozen=True)
class RouteCharge:
    """一条线路的核定费用（expected_cents）。"""

    route: str
    expected_cents: int


@dataclass(frozen=True)
class RouteDeduction:
    route: str
    expected_cents: int
    deducted_cents: int


@dataclass(frozen=True)
class DeductionAllocation:
    deduction_cents: int
    refunded_cents: int
    lines: tuple[RouteDeduction, ...]

    @property
    def lines_total_cents(self) -> int:
        return sum(line.deducted_cents for line in self.lines)


def as_int_cents(value: int) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise TypeError("金额必须为整数分")
    return value


def clamp_request(requested_cents: int, available_cents: int) -> int:
    """受理时报的抵扣上限与实际可占的金额。

    余额不足照剩余占，因此实际占款 = min(申报上限, 可用余额)，且不为负。
    """
    requested = max(0, as_int_cents(requested_cents))
    available = max(0, as_int_cents(available_cents))
    return min(requested, available)


def allocate_deduction(charges, deduction_cents: int) -> DeductionAllocation:
    """把本批实扣按线路分摊，未用完的占款退回。

    抵扣顺序：核定费用从高到低；同额按线路号从小到大。
    逐线路抵扣不超过该线路核定费用，实扣不超过全批核定费用合计。
    """
    deduction = max(0, as_int_cents(deduction_cents))

    merged: dict[str, int] = {}
    for charge in charges:
        cents = as_int_cents(charge.expected_cents)
        if cents < 0:
            raise ValueError("核定费用不能为负")
        merged[charge.route] = merged.get(charge.route, 0) + cents

    ordered = sorted(merged.items(), key=lambda item: (-item[1], item[0]))
    remaining = deduction
    lines = []
    for route, expected in ordered:
        taken = min(expected, remaining)
        remaining -= taken
        lines.append(RouteDeduction(route=route, expected_cents=expected, deducted_cents=taken))

    applied = deduction - remaining
    return DeductionAllocation(
        deduction_cents=applied,
        refunded_cents=max(0, as_int_cents(deduction_cents)) - applied,
        lines=tuple(lines),
    )


def percent_of(amount_cents: int, percent: int) -> int:
    """按整百分点取整（四舍五入到分），用于申报抵扣上限。"""
    amount = max(0, as_int_cents(amount_cents))
    if isinstance(percent, bool) or not isinstance(percent, int) or not 0 <= percent <= 100:
        raise ValueError("抵扣上限百分比必须在 0 到 100 之间")
    exact = Decimal(amount) * Decimal(percent) / Decimal(100)
    return int(exact.quantize(Decimal("1"), rounding=ROUND_HALF_UP))


def requested_ceiling(checkable_cents: int, requested_cents: int | None, percent: int) -> int:
    """一批的申报抵扣上限：显式金额优先，否则按核定费用合计的百分比。"""
    if requested_cents is not None:
        return max(0, as_int_cents(requested_cents))
    return percent_of(checkable_cents, percent)
