"""预付款占款与实扣规则的纯函数测试（不依赖数据库）。"""
import pytest

from src.domain.ledger import (
    RouteCharge, allocate_deduction, clamp_request, percent_of, requested_ceiling,
)


def test_clamp_holds_remaining_when_balance_short():
    assert clamp_request(5000, 1200) == 1200


def test_clamp_never_negative():
    assert clamp_request(500, -10) == 0
    assert clamp_request(-1, 500) == 0


def test_requested_ceiling_prefers_explicit_amount():
    assert requested_ceiling(10_000, 1_234, 50) == 1_234
    assert requested_ceiling(10_000, None, 50) == 5_000


def test_percent_rounds_half_up_to_cents():
    assert percent_of(3251, 50) == 1626  # 1625.5 -> 1626
    assert percent_of(0, 100) == 0


def test_allocate_by_amount_descending():
    allocation = allocate_deduction(
        [RouteCharge("EAST", 1000), RouteCharge("WEST", 3000)], 2500,
    )
    assert [line.route for line in allocation.lines] == ["WEST", "EAST"]
    assert [line.deducted_cents for line in allocation.lines] == [2500, 0]
    assert allocation.lines_total_cents == allocation.deduction_cents == 2500
    assert allocation.refunded_cents == 0


def test_allocate_ties_by_route_code_ascending():
    allocation = allocate_deduction(
        [RouteCharge("R2", 800), RouteCharge("R1", 800)], 1000,
    )
    assert allocation.lines[0].route == "R1"
    assert allocation.lines[0].deducted_cents == 800
    assert allocation.lines[1].deducted_cents == 200
    assert allocation.lines_total_cents == 1000


def test_allocate_caps_at_expected_total_and_refunds_rest():
    allocation = allocate_deduction(
        [RouteCharge("EAST", 700), RouteCharge("WEST", 300)], 5000,
    )
    assert allocation.deduction_cents == 1000
    assert allocation.refunded_cents == 4000
    assert allocation.lines_total_cents == 1000


def test_allocate_sums_duplicate_routes():
    allocation = allocate_deduction(
        [RouteCharge("EAST", 400), RouteCharge("EAST", 600)], 800,
    )
    assert len(allocation.lines) == 1
    assert allocation.lines[0].expected_cents == 1000
    assert allocation.lines[0].deducted_cents == 800


def test_allocate_zero_deduction_refunds_everything():
    allocation = allocate_deduction([RouteCharge("EAST", 700)], 0)
    assert allocation.deduction_cents == 0
    assert allocation.refunded_cents == 0
    assert allocation.lines_total_cents == 0


def test_non_integer_money_rejected():
    with pytest.raises(TypeError):
        clamp_request(1.5, 100)
