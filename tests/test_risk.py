from datetime import datetime, timedelta, timezone

import pytest

from kalshi_bot.config import Limits
from kalshi_bot.journal import Journal
from kalshi_bot.portfolio import CalculatedSnapshot
from kalshi_bot.risk import RiskEngine, RiskSnapshot


def make_risk(tmp_path):
    return RiskEngine(Limits(), Journal(tmp_path / "journal.db"), tmp_path / "HALT")


def snapshot(
    *,
    equity_microcents: int = 100_000_000,
    positions: dict[str, int] | None = None,
    reserved_microcents: int = 0,
    resting_tickers: frozenset[str] = frozenset(),
) -> RiskSnapshot:
    return RiskSnapshot(
        equity_microcents=equity_microcents,
        signed_positions_hundredths=positions or {},
        reserved_microcents=reserved_microcents,
        resting_tickers=resting_tickers,
    )


def test_signed_risk_public_api_is_available():
    assert RiskSnapshot is not None


def test_buy_no_counts_as_exposure_even_though_v2_instruction_is_an_ask(tmp_path):
    ok, reason = make_risk(tmp_path).check(
        intent="buy_no",
        ticker="T",
        count_hundredths=10_000,
        limit_price_microcents=600_000,
        snapshot=snapshot(),
    )

    assert not ok and "per-market cap" in reason


def test_reduce_yes_requires_existing_long_inventory(tmp_path):
    ok, reason = make_risk(tmp_path).check(
        "reduce_yes", "T", 100, 500_000, snapshot()
    )

    assert not ok
    assert reason == "cannot reduce YES without sufficient long YES inventory"


def test_reduce_yes_cannot_cross_through_zero(tmp_path):
    ok, reason = make_risk(tmp_path).check(
        "reduce_yes", "T", 200, 500_000, snapshot(positions={"T": 100})
    )

    assert not ok
    assert reason == "cannot reduce YES without sufficient long YES inventory"


def test_reduce_no_requires_existing_negative_yes_inventory(tmp_path):
    ok, reason = make_risk(tmp_path).check(
        "reduce_no", "T", 100, 500_000, snapshot()
    )

    assert not ok
    assert reason == "cannot reduce NO without sufficient long NO inventory"


def test_reduce_no_accepts_a_signed_no_position_without_exposure_caps(tmp_path):
    ok, reason = make_risk(tmp_path).check(
        "reduce_no",
        "T",
        100,
        500_000,
        snapshot(equity_microcents=1_000_000, positions={"T": -100, "OTHER": 10_000}),
    )

    assert ok, reason


def test_buy_yes_counts_exact_fixed_point_fee_against_the_market_cap(tmp_path):
    ok, reason = make_risk(tmp_path).check(
        "buy_yes",
        "T",
        10,
        990_000,
        snapshot(equity_microcents=1_000_000),
    )

    # 0.10 contracts at 99c costs 99,000 microcents plus a rounded-up 1c fee.
    assert not ok and "per-market cap" in reason


def test_total_cap_includes_existing_signed_exposure_and_reserve(tmp_path):
    ok, reason = make_risk(tmp_path).check(
        "buy_yes",
        "T",
        100,
        500_000,
        snapshot(positions={"OTHER": 5_000}, reserved_microcents=1),
    )

    assert not ok and "total exposure" in reason


def test_unknown_economic_intent_is_rejected(tmp_path):
    ok, reason = make_risk(tmp_path).check(
        "sell_yes", "T", 100, 500_000, snapshot()
    )

    assert not ok
    assert reason == "sanity: unknown economic intent 'sell_yes'"


@pytest.mark.parametrize("limit_price_microcents", [500_000.0, True])
def test_risk_rejects_non_integer_fixed_point_prices_before_arithmetic(
    tmp_path, limit_price_microcents
):
    ok, reason = make_risk(tmp_path).check(
        "buy_yes", "T", 100, limit_price_microcents, snapshot()
    )

    assert not ok
    assert reason == "sanity: limit price must be an integer fixed-point value"


@pytest.mark.parametrize("count_hundredths", [100.0, True])
def test_risk_rejects_non_integer_fixed_point_counts_before_arithmetic(
    tmp_path, count_hundredths
):
    ok, reason = make_risk(tmp_path).check(
        "buy_yes", "T", count_hundredths, 500_000, snapshot()
    )

    assert not ok
    assert reason == "sanity: count must be an integer fixed-point value"


def test_halt_file_still_blocks_runs(tmp_path):
    risk = make_risk(tmp_path)
    (tmp_path / "HALT").touch()

    ok, reason = risk.pre_run_check(10_000)

    assert not ok and "kill switch" in reason


def test_expired_daily_halt_allows_trading(tmp_path):
    risk = make_risk(tmp_path)
    risk.journal.set_flag(
        "halt_until", (datetime.now(timezone.utc) - timedelta(hours=1)).isoformat()
    )

    ok, _ = risk.pre_run_check(10_000)

    assert ok


def test_daily_loss_gate_uses_reconciled_portfolio_equity(tmp_path):
    risk = make_risk(tmp_path)
    risk.journal.record_portfolio_snapshot(CalculatedSnapshot(100_000_000, 0, 0, 0, 100_000_000))

    ok, reason = risk.pre_run_check(89_000_000)

    assert not ok
    assert "daily loss limit hit" in reason


def test_drawdown_gate_uses_reconciled_portfolio_equity(tmp_path):
    risk = make_risk(tmp_path)
    risk.journal.record_portfolio_snapshot(CalculatedSnapshot(100_000_000, 0, 0, 0, 100_000_000))

    ok, reason = risk.pre_run_check(69_000_000)

    assert not ok
    assert "drawdown breached" in reason
