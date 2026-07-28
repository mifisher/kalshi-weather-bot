from dataclasses import replace
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal

from kalshi_bot.evaluation import (
    CandidateEvaluation,
    GreaterThan,
    WeatherObservation,
    brier_score,
    climatology_brier_score,
    evaluate_candidate,
    expected_calibration_error,
    probability_from_empirical_errors,
    split_by_issue_time,
)
from kalshi_bot.portfolio import OrderBook
from kalshi_bot.scanner import WeatherCandidate
from kalshi_bot.weather import ForecastSnapshot


NOW = datetime(2026, 7, 11, 12, tzinfo=timezone.utc)


def observation(
    *,
    index: int = 0,
    forecast_high: int = 80,
    final_high: int = 81,
    probability: Decimal | None = Decimal("0.5"),
) -> WeatherObservation:
    return WeatherObservation(
        station="KMDW",
        target_date=date(2026, 7, 12) + timedelta(days=index),
        forecast_issued_at=NOW - timedelta(days=200 - index),
        forecast_high=forecast_high,
        model_probability=probability,
        candidate_ticker=f"KXHIGHCHI-{index}",
        rule_text_hash="rule-hash",
        strike=GreaterThan(80),
        final_reported_high=final_high,
        final_yes_outcome=final_high > 80,
    )


def make_history(count: int, *, final_high: int = 81) -> list[WeatherObservation]:
    return [observation(index=index, final_high=final_high) for index in range(count)]


def eligible_history() -> list[WeatherObservation]:
    return [
        observation(index=index, final_high=81 if index < 39 else 80)
        for index in range(80)
    ] + [
        observation(index=index, final_high=81 if index < 90 else 80)
        for index in range(80, 100)
    ]


def edge_history() -> list[WeatherObservation]:
    return [
        observation(index=index, final_high=81 if index < 78 else 80)
        for index in range(80)
    ] + [
        observation(index=index, final_high=81 if index < 99 else 80)
        for index in range(80, 100)
    ]


def candidate(*, yes_bid: int = 40, yes_ask: int = 42, no_bid: int = 58, no_ask: int = 60) -> WeatherCandidate:
    forecast = ForecastSnapshot(
        station="KMDW",
        target_date=date(2026, 7, 12),
        high_fahrenheit=80,
        issued_at=NOW - timedelta(hours=1),
        point_url="https://example.test/point",
        hourly_url="https://example.test/hourly",
    )
    return WeatherCandidate(
        ticker="KXHIGHCHI-26JUL12-T80",
        title="Chicago high above 80",
        station="KMDW",
        target_date=forecast.target_date,
        forecast=forecast,
        forecast_high=forecast.high_fahrenheit,
        yes_bid=yes_bid,
        yes_ask=yes_ask,
        no_bid=no_bid,
        no_ask=no_ask,
        volume=10,
        close_time=(NOW + timedelta(hours=13)).isoformat(),
        floor_strike=80,
        cap_strike=None,
        model_prob=0.5,
        edge_yes_cents=0,
        edge_no_cents=0,
    )


DEEP_BOOK = OrderBook(
    ticker="KXHIGHCHI-26JUL12-T80",
    yes_bids=((400_000, 100),),
    yes_asks=((420_000, 100),),
)


def test_collector_gate_requires_100_resolved_observations():
    result = evaluate_candidate(candidate(), history=make_history(99), book=DEEP_BOOK, now=NOW)

    assert result.allowed is False
    assert result.reason == "insufficient calibration observations: 99 < 100"
    assert result.model_probability is None


def test_empirical_error_model_uses_only_training_observations():
    training = [observation(forecast_high=80, final_high=81) for _ in range(80)]

    probability = probability_from_empirical_errors(80, GreaterThan(80), training)

    assert probability == Decimal("81") / Decimal("82")


def test_temporal_holdout_scores_recompute_predictions_from_training_only():
    history = [
        observation(index=index, final_high=81 if index < 39 else 80, probability=Decimal("0"))
        for index in range(80)
    ] + [
        observation(index=index, final_high=81 if index < 90 else 80, probability=Decimal("1"))
        for index in range(80, 100)
    ]

    training, holdout = split_by_issue_time(history)
    result = evaluate_candidate(candidate(), history, DEEP_BOOK, NOW)

    assert len(training) == 80
    assert len(holdout) == 20
    assert result.reason == "collector mode"
    assert result.model_probability == Decimal("40") / Decimal("82")


def test_expected_calibration_error_uses_five_equal_width_bins():
    calibrated = [
        observation(index=index, final_high=80 if index % 2 else 81, probability=Decimal("0.5"))
        for index in range(10)
    ]

    assert expected_calibration_error(calibrated, bins=5) == Decimal("0")


def test_brier_baseline_uses_training_yes_rate_for_every_holdout_observation():
    training = make_history(8, final_high=81) + make_history(2, final_high=80)
    holdout = make_history(2, final_high=81) + make_history(2, final_high=80)

    assert climatology_brier_score(training, holdout) == Decimal("0.34")
    assert brier_score(holdout) == Decimal("0.25")


def test_gate_rejects_holdout_with_five_bin_calibration_error_above_threshold():
    history = [
        observation(index=index, final_high=81 if index < 39 else 80)
        for index in range(80)
    ] + [observation(index=index, final_high=81) for index in range(80, 100)]

    result = evaluate_candidate(candidate(), history, DEEP_BOOK, NOW)

    assert result.allowed is False
    assert result.reason == "five-bin calibration error exceeds 0.05"


def test_gate_rejects_model_that_does_not_beat_training_climatology_baseline():
    result = evaluate_candidate(candidate(), make_history(100), DEEP_BOOK, NOW)

    assert result.allowed is False
    assert result.reason == "Brier score does not beat climatology baseline"


def test_gate_rejects_stale_forecast_after_calibration_passes():
    stale = replace(candidate(), forecast=replace(candidate().forecast, issued_at=NOW - timedelta(hours=7)))

    result = evaluate_candidate(stale, eligible_history(), DEEP_BOOK, NOW)

    assert result.allowed is False
    assert result.reason == "forecast is older than six hours"


def test_gate_rejects_market_inside_twelve_hour_close_cutoff_after_calibration_passes():
    closing = replace(candidate(), close_time=(NOW + timedelta(hours=11)).isoformat())

    result = evaluate_candidate(closing, eligible_history(), DEEP_BOOK, NOW)

    assert result.allowed is False
    assert result.reason == "market is within twelve-hour close cutoff"


def test_gate_rejects_edge_that_does_not_clear_two_ticks_and_fees():
    result = evaluate_candidate(
        candidate(yes_bid=95, yes_ask=97, no_bid=0, no_ask=2),
        edge_history(),
        OrderBook("KXHIGHCHI-26JUL12-T80", ((950_000, 100),), ((970_000, 100),)),
        NOW,
        mode="demo_order",
    )

    assert result.allowed is False
    assert result.reason == "net edge does not clear fees and two-tick reserve"


def test_collector_mode_refuses_even_when_training_metrics_quote_and_depth_pass():
    result = evaluate_candidate(candidate(), eligible_history(), DEEP_BOOK, NOW)

    assert result.allowed is False
    assert result.reason == "collector mode"
    assert result.side == "buy_yes"
    assert result.net_edge_microcents > 0


def test_demo_order_mode_allows_the_higher_positive_passive_side_when_depth_is_one_contract():
    result = evaluate_candidate(candidate(), eligible_history(), DEEP_BOOK, NOW, mode="demo_order")

    assert result.allowed is True
    assert result.reason == "eligible for one demo order"
    assert result.side == "buy_yes"
    assert result.passive_price_microcents == 400_000


def test_buy_yes_rejects_candidate_bid_that_is_not_an_actual_top_bid_level():
    mismatched_book = OrderBook(
        "KXHIGHCHI-26JUL12-T80", ((390_000, 100),), ((420_000, 100),)
    )

    result = evaluate_candidate(candidate(), eligible_history(), mismatched_book, NOW, mode="demo_order")

    assert result.allowed is False
    assert result.reason == "net edge does not clear fees and two-tick reserve"


def test_buy_yes_rejects_when_proposed_bid_crosses_actual_best_yes_ask():
    crossing_book = OrderBook(
        "KXHIGHCHI-26JUL12-T80", ((400_000, 100),), ((400_000, 100),)
    )

    result = evaluate_candidate(candidate(), eligible_history(), crossing_book, NOW, mode="demo_order")

    assert result.allowed is False
    assert result.reason == "net edge does not clear fees and two-tick reserve"


def test_buy_no_rejects_when_yes_ask_level_does_not_match_inverse_no_bid():
    no_candidate = candidate(yes_bid=0, yes_ask=2, no_bid=40, no_ask=42)
    mismatched_book = OrderBook(
        "KXHIGHCHI-26JUL12-T80", ((580_000, 100),), ((590_000, 100),)
    )

    result = evaluate_candidate(no_candidate, eligible_history(), mismatched_book, NOW, mode="demo_order")

    assert result.allowed is False
    assert result.reason == "net edge does not clear fees and two-tick reserve"


def test_buy_no_rejects_when_proposed_yes_ask_crosses_actual_best_yes_bid():
    no_candidate = candidate(yes_bid=0, yes_ask=2, no_bid=40, no_ask=42)
    crossing_book = OrderBook(
        "KXHIGHCHI-26JUL12-T80", ((600_000, 100),), ((600_000, 100),)
    )

    result = evaluate_candidate(no_candidate, eligible_history(), crossing_book, NOW, mode="demo_order")

    assert result.allowed is False
    assert result.reason == "net edge does not clear fees and two-tick reserve"


def test_candidate_evaluation_captures_exact_book_levels_and_single_reason():
    evaluation = CandidateEvaluation.from_result(candidate(), DEEP_BOOK, evaluate_candidate(
        candidate(), make_history(99), DEEP_BOOK, NOW
    ))

    assert evaluation.yes_bids == ((400_000, 100),)
    assert evaluation.yes_asks == ((420_000, 100),)
    assert evaluation.reason == "insufficient calibration observations: 99 < 100"
