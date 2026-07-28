from kalshi_bot.domain import ExchangeFill, ExchangeOrder, ExchangeSettlement
from datetime import date, datetime, timezone
from decimal import Decimal

from kalshi_bot.evaluation import CandidateEvaluation, GreaterThan, WeatherObservation
from kalshi_bot.journal import Journal
from kalshi_bot.portfolio import CalculatedSnapshot

D = {"ticker": "T1", "action": "buy", "side": "yes", "price_cents": 40,
     "count": 5, "confidence": 0.7, "thesis": "test"}


def test_decision_roundtrip(tmp_path):
    j = Journal(tmp_path / "j.db")
    did = j.record_decision("run1", D, "placed")
    rows = j.decisions_for_report("2000-01-01T00:00:00+00:00")
    assert rows == []  # wrong day window start... but ts >= start so actually included
    # decisions_for_report uses >= day start; use today's date instead
    from datetime import datetime, timezone
    today = datetime.now(timezone.utc).date().isoformat() + "T00:00:00+00:00"
    rows = j.decisions_for_report(today)
    assert len(rows) == 1 and rows[0]["id"] == did and rows[0]["status"] == "placed"


def test_rejected_decision_records_reason(tmp_path):
    j = Journal(tmp_path / "j.db")
    j.record_decision("run1", D, "rejected", reject_reason="per-market cap")
    from datetime import datetime, timezone
    today = datetime.now(timezone.utc).date().isoformat() + "T00:00:00+00:00"
    assert j.decisions_for_report(today)[0]["reject_reason"] == "per-market cap"


def test_snapshot_peak_and_latest(tmp_path):
    j = Journal(tmp_path / "j.db")
    j.record_snapshot(10000, 0)
    j.record_snapshot(9000, 2000)   # equity 11000 (peak)
    j.record_snapshot(8000, 1000)   # equity 9000 (latest)
    assert j.equity_peak_cents() == 11000
    assert j.latest_equity_cents() == 9000


def test_day_start_falls_back_to_previous_snapshot(tmp_path):
    j = Journal(tmp_path / "j.db")
    j.record_snapshot(5000, 0)
    # a query for a far-future day start should fall back to the last prior snapshot
    assert j.equity_at_day_start_cents("2999-01-01T00:00:00+00:00") == 5000
    # a query for a day before any snapshot returns None
    assert j.equity_at_day_start_cents("1999-01-01T00:00:00+00:00") is None


def test_flags_persist_across_reconnect(tmp_path):
    path = tmp_path / "j.db"
    j1 = Journal(path)
    j1.set_flag("permanent_halt", "drawdown breached")
    j2 = Journal(path)
    assert j2.get_flag("permanent_halt") == "drawdown breached"
    assert j2.get_flag("missing") is None


def test_flag_overwrite(tmp_path):
    j = Journal(tmp_path / "j.db")
    j.set_flag("halt_until", "a")
    j.set_flag("halt_until", "b")
    assert j.get_flag("halt_until") == "b"


def test_order_roundtrip(tmp_path):
    j = Journal(tmp_path / "j.db")
    did = j.record_decision("run1", D, "placed")
    oid = j.record_order(did, {"order_id": "o-9"}, D, "resting")
    assert oid == 1


def test_exchange_records_and_calculated_snapshot_upsert_without_touching_legacy_tables(tmp_path):
    j = Journal(tmp_path / "j.db")
    order = ExchangeOrder(
        "order-1", "client-1", "T", "yes", "buy", "bid", "resting", 500_000,
        500_000, 0, 100, 100, 0, 0, 0, 0,
        "2026-07-11T01:02:03Z", "2026-07-11T01:02:03Z",
    )
    fill = ExchangeFill(
        "fill-1", "order-1", "T", "yes", "buy", "bid", 100, 500_000, 500_000,
        False, 0, "2026-07-11T01:02:03Z",
    )
    settlement = ExchangeSettlement(
        "T", "yes", 100, 500_000, 0, 0, 1_000_000, 0, 1_000_000,
        "2026-07-11T01:02:03Z",
    )
    snapshot = CalculatedSnapshot(100_000_000, 500_000, 7_000_000, 2_550_000, 97_950_000)

    j.upsert_exchange_order(order)
    j.upsert_exchange_order(order)
    j.upsert_fill(fill)
    j.upsert_fill(fill)
    j.upsert_settlement(settlement)
    j.upsert_settlement(settlement)
    snapshot_id = j.record_portfolio_snapshot(snapshot)

    assert snapshot_id == 1
    assert j.count_rows("exchange_orders") == 1
    assert j.count_rows("fills") == 1
    assert j.count_rows("settlements") == 1
    assert j.count_rows("portfolio_snapshots") == 1
    assert j.count_rows("orders") == 0


def test_weather_observations_and_candidate_evaluations_preserve_collector_audit_facts(tmp_path):
    j = Journal(tmp_path / "j.db")
    observed_at = datetime(2026, 7, 11, 10, tzinfo=timezone.utc)
    observation = WeatherObservation(
        station="KMDW",
        target_date=date(2026, 7, 12),
        forecast_issued_at=observed_at,
        forecast_high=80,
        model_probability=None,
        candidate_ticker="KXHIGHCHI-26JUL12-T80",
        rule_text_hash="abc123",
        strike=GreaterThan(80),
        final_reported_high=81,
        final_yes_outcome=True,
    )
    evaluation = CandidateEvaluation(
        candidate_ticker="KXHIGHCHI-26JUL12-T80",
        station="KMDW",
        target_date=date(2026, 7, 12),
        model_probability=None,
        side=None,
        passive_price_microcents=None,
        net_edge_microcents=None,
        yes_bids=((500_000, 100),),
        yes_asks=((520_000, 100),),
        allowed=False,
        reason="insufficient calibration observations: 99 < 100",
    )

    j.record_weather_observation(observation)
    j.record_candidate_evaluation(evaluation)

    stored_observation = j.weather_observations()[0]
    stored_evaluation = j.candidate_evaluations()[0]
    assert stored_observation["station"] == "KMDW"
    assert stored_observation["model_probability"] is None
    assert stored_observation["final_yes_outcome"] == 1
    assert stored_evaluation["yes_bids"] == "[[500000,100]]"
    assert stored_evaluation["reason"] == "insufficient calibration observations: 99 < 100"


def test_weather_observation_is_idempotent_per_station_target_and_forecast_issue(tmp_path):
    journal = Journal(tmp_path / "j.db")
    issued_at = datetime(2026, 7, 11, 10, tzinfo=timezone.utc)
    first = WeatherObservation(
        station="KMDW", target_date=date(2026, 7, 12), forecast_issued_at=issued_at,
        forecast_high=80, model_probability=None, candidate_ticker="first-strike",
        rule_text_hash="first", strike=GreaterThan(80), final_reported_high=None,
        final_yes_outcome=None,
    )
    second = WeatherObservation(
        station="KMDW", target_date=date(2026, 7, 12), forecast_issued_at=issued_at,
        forecast_high=80, model_probability=None, candidate_ticker="second-strike",
        rule_text_hash="second", strike=GreaterThan(81), final_reported_high=None,
        final_yes_outcome=None,
    )

    journal.record_weather_observation(first)
    journal.record_weather_observation(second)

    rows = journal.weather_observations()
    assert len(rows) == 1
    assert rows[0]["candidate_ticker"] == "first-strike"


def test_resolved_weather_observation_feeds_station_calendar_lead_history(tmp_path):
    journal = Journal(tmp_path / "j.db")
    issued_at = datetime(2026, 7, 10, 9, tzinfo=timezone.utc)
    observation = WeatherObservation(
        station="KMDW", target_date=date(2026, 7, 12), forecast_issued_at=issued_at,
        forecast_high=80, model_probability=Decimal("0.5"), candidate_ticker="KXHIGHCHI-26JUL12-T80",
        rule_text_hash="canonical", strike=GreaterThan(80), final_reported_high=None,
        final_yes_outcome=None,
    )
    journal.record_weather_observation(observation)

    assert journal.resolve_weather_observation(observation, 82)
    history = journal.observations_for("KMDW", 2)

    assert len(history) == 1
    assert history[0].final_reported_high == 82
    assert history[0].final_yes_outcome is True
