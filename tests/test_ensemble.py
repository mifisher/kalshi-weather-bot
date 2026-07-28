from decimal import Decimal

import pytest

from kalshi_bot.ensemble import (
    EnsembleCorrection,
    MIN_SIGMA,
    fit_ensemble_correction,
    probability_from_ensemble,
)
from kalshi_bot.evaluation import BetweenInclusive, GreaterThan, LessThanOrEqual


def test_strike_at_forecast_is_near_half():
    # ">84" with forecast 85 -> resolves yes at 85+, so slightly above half
    p = probability_from_ensemble(85, 3.0, GreaterThan(84))
    assert Decimal("0.5") < p < Decimal("0.75")


def test_tighter_spread_pushes_probability_toward_certainty():
    strike = GreaterThan(80)  # forecast 85 clears it comfortably
    tight = probability_from_ensemble(85, 1.0, strike)
    wide = probability_from_ensemble(85, 6.0, strike)
    assert tight > wide, "a confident forecast should be more certain"


def test_per_day_spread_changes_tail_pricing():
    """The whole point of the model: identical forecast, different spread,
    materially different tail probability."""
    strike = GreaterThan(90)  # 5F above a forecast of 85
    calm = probability_from_ensemble(85, 1.0, strike)
    volatile = probability_from_ensemble(85, 5.0, strike)
    assert volatile > calm * 5


def test_above_and_below_strikes_are_complementary():
    above = probability_from_ensemble(85, 3.0, GreaterThan(85))
    below = probability_from_ensemble(85, 3.0, LessThanOrEqual(85))
    assert abs((above + below) - Decimal("1")) < Decimal("0.01")


def test_bracket_strike_supported():
    p = probability_from_ensemble(85, 3.0, BetweenInclusive(84, 86))
    assert Decimal("0.2") < p < Decimal("0.6")


def test_bracket_ladder_sums_to_one():
    parts = [
        probability_from_ensemble(85, 3.0, LessThanOrEqual(83)),
        probability_from_ensemble(85, 3.0, BetweenInclusive(84, 86)),
        probability_from_ensemble(85, 3.0, GreaterThan(86)),
    ]
    assert abs(sum(parts) - Decimal("1")) < Decimal("0.02")


def test_probability_never_saturates():
    """A far-out strike must not return exactly 0/1 — betting infinite odds
    on a rounding artifact is how you lose a bankroll."""
    p = probability_from_ensemble(85, 1.0, GreaterThan(140))
    assert p > 0
    assert probability_from_ensemble(85, 1.0, LessThanOrEqual(140)) < 1


def test_zero_spread_is_clamped_not_degenerate():
    p = probability_from_ensemble(85, 0.0, GreaterThan(84))
    assert Decimal("0") < p < Decimal("1")


def test_bias_shifts_the_distribution():
    strike = GreaterThan(87)
    plain = probability_from_ensemble(85, 3.0, strike)
    warm = probability_from_ensemble(
        85, 3.0, strike, EnsembleCorrection(bias=3.0))
    assert warm > plain


def test_inflation_widens_the_distribution():
    strike = GreaterThan(91)
    plain = probability_from_ensemble(85, 2.0, strike)
    inflated = probability_from_ensemble(
        85, 2.0, strike, EnsembleCorrection(inflation=2.5))
    assert inflated > plain


def test_fit_recovers_bias():
    # actual always runs 2F warmer than forecast
    samples = [(80 + i, 2.0, 82 + i) for i in range(20)]
    correction = fit_ensemble_correction(samples)
    assert correction.bias == pytest.approx(2.0)


def test_fit_detects_underdispersion():
    """Published spread of 1F but errors actually swing +/-4F -> inflate."""
    samples = [(80, 1.0, 80 + e) for e in (-4, 4) * 15]
    correction = fit_ensemble_correction(samples)
    assert correction.inflation > 3


def test_fit_handles_degenerate_input():
    assert fit_ensemble_correction([]) == EnsembleCorrection()
    assert fit_ensemble_correction([(80, 0.0, 81)]) == EnsembleCorrection()


def test_min_sigma_is_respected():
    assert MIN_SIGMA > 0
