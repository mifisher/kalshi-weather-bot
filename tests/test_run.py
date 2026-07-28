from dataclasses import replace
from datetime import date, datetime, timezone
from pathlib import Path
from unittest.mock import MagicMock

from kalshi_bot import run as run_mod
from kalshi_bot.config import Settings
from kalshi_bot.domain import (
    ExchangeFill,
    ExchangeOrder,
    ExchangeSettlement,
    MarketPosition,
    PortfolioState,
)
from kalshi_bot.evaluation import EligibilityResult, GreaterThan, WeatherObservation
from kalshi_bot.journal import Journal
from kalshi_bot import journal as journal_mod
from kalshi_bot.portfolio import CalculatedSnapshot, OrderBook
from kalshi_bot.report import daily_report
from kalshi_bot.scanner import WeatherCandidate
from kalshi_bot.weather import ForecastSnapshot


NOW = datetime(2026, 7, 10, 20, tzinfo=timezone.utc)
SNAPSHOT = CalculatedSnapshot(
    available_balance_microcents=100_000_000,
    conservative_position_value_microcents=0,
    reported_position_value_microcents=0,
    open_order_reserve_microcents=0,
    account_equity_microcents=100_000_000,
)


def collector_settings(tmp_path: Path) -> Settings:
    key = tmp_path / "key.pem"
    key.write_text("dummy")
    return Settings(
        env="demo", base_url="https://external-api.demo.kalshi.co",
        prefix="/trade-api/v2", key_id="k", private_key_path=key, home=tmp_path,
    )


def candidate() -> WeatherCandidate:
    forecast = ForecastSnapshot(
        station="KMDW", target_date=date(2026, 7, 12), high_fahrenheit=80,
        issued_at=datetime(2026, 7, 10, 9, tzinfo=timezone.utc),
        point_url="https://example.test/point", hourly_url="https://example.test/hourly",
    )
    return WeatherCandidate(
        ticker="KXHIGHCHI-26JUL12-T80", title="Chicago high", station="KMDW",
        target_date=date(2026, 7, 12), forecast=forecast, forecast_high=80,
        yes_bid=40, yes_ask=42, no_bid=58, no_ask=60, volume=100,
        close_time="2026-07-13T00:00:00Z", floor_strike=80, cap_strike=None,
        model_prob=0.5, edge_yes_cents=0, edge_no_cents=0,
    )


def reconciled_client() -> MagicMock:
    client = MagicMock()
    client.get_portfolio_state.return_value = PortfolioState(100_000_000, 0, ())
    client.get_resting_orders.return_value = []
    client.get_orderbook.return_value = {"yes": [(400_000, 100)], "no": [(580_000, 100)]}
    return client


def collector_evaluation() -> EligibilityResult:
    return EligibilityResult(False, "collector mode")


def current_v2_collector_client() -> MagicMock:
    """A reconciliation fixture with current V2 lifecycle records."""
    order = ExchangeOrder(
        order_id="resting-1", client_order_id="client-1", ticker="KXHIGHCHI-26JUL12-T80",
        side="yes", action="buy", book_side="bid", status="resting",
        yes_price_microcents=430_000, no_price_microcents=570_000,
        filled_count_hundredths=0, remaining_count_hundredths=100,
        initial_count_hundredths=100, taker_fill_cost_microcents=0,
        maker_fill_cost_microcents=0, taker_fees_microcents=0,
        maker_fees_microcents=0, created_time="2026-07-10T10:00:00+00:00",
        last_update_time="2026-07-10T10:00:00+00:00",
    )
    fill = ExchangeFill(
        fill_id="fill-1", order_id="resting-1", ticker=order.ticker,
        side="yes", action="buy", book_side="bid", count_hundredths=100,
        yes_price_microcents=430_000, no_price_microcents=570_000,
        is_taker=False, fee_microcents=0, created_time="2026-07-10T10:00:00+00:00",
    )
    settlement = ExchangeSettlement(
        ticker="KXHIGHCHI-26JUL09-T79", market_result="yes",
        yes_count_hundredths=100, yes_total_cost_microcents=400_000,
        no_count_hundredths=0, no_total_cost_microcents=0,
        revenue_microcents=1_000_000, fee_microcents=10_000,
        settlement_value_microcents=1_000_000, settled_time="2026-07-10T11:00:00+00:00",
    )
    client = MagicMock()
    client.get_portfolio_state.return_value = PortfolioState(
        available_balance_microcents=100_000_000,
        reported_position_value_microcents=450_000,
        positions=(MarketPosition(order.ticker, 100, 430_000, 0, 0),),
    )
    client.get_orderbook.return_value = {
        "yes": [(450_000, 100)], "no": [(530_000, 100)]
    }
    client.get_resting_orders.return_value = [{"order_id": order.order_id}]
    client.get_order.return_value = order
    client.get_fills.return_value = [fill]
    client.get_settlements.return_value = [settlement]
    return client


def test_collector_run_reconciles_and_records_candidates_without_an_order(monkeypatch, tmp_path):
    settings = collector_settings(tmp_path)
    client = reconciled_client()
    reconciliations = []
    requested_groups = []
    evaluated = []

    monkeypatch.setattr(run_mod, "KalshiClient", lambda *_: client)
    monkeypatch.setattr(
        run_mod,
        "reconcile_with_risk_snapshot",
        lambda *_: reconciliations.append(1) or (SNAPSHOT, run_mod.RiskSnapshot(100_000_000, {}, 0, frozenset())),
    )
    monkeypatch.setattr(run_mod, "scan_weather", lambda *_, **__: [candidate()])
    monkeypatch.setattr(
        Journal,
        "observations_for",
        lambda _journal, station, lead_bucket: requested_groups.append((station, lead_bucket)) or (),
    )
    monkeypatch.setattr(
        run_mod,
        "evaluate_candidate",
        lambda actual, history, book, now, *, mode: evaluated.append((actual, history, book, now, mode))
        or collector_evaluation(),
    )
    execute_order = MagicMock()
    monkeypatch.setattr(run_mod, "execute_demo_order", execute_order)
    monkeypatch.setattr(run_mod, "utc_now", lambda: NOW)

    assert run_mod.run_once(settings) == 0

    assert reconciliations == [1, 1]
    assert requested_groups == [("KMDW", 2)]
    assert evaluated[0][1] == ()
    assert evaluated[0][2] == OrderBook("KXHIGHCHI-26JUL12-T80", ((400_000, 100),), ((420_000, 100),))
    assert evaluated[0][4] == "collector"
    assert Journal(settings.db_path).candidate_evaluation_count() == 1
    execute_order.assert_not_called()
    assert not hasattr(run_mod, "decide")
    assert not hasattr(run_mod, "make_decider_client")


def test_halted_collector_still_records_candidates_without_an_order(monkeypatch, tmp_path):
    settings = collector_settings(tmp_path)
    client = reconciled_client()
    risk = MagicMock()
    risk.pre_run_check.return_value = (False, "permanent halt: drawdown")
    scanner = MagicMock(return_value=[candidate()])
    execute_order = MagicMock()

    monkeypatch.setattr(run_mod, "KalshiClient", lambda *_: client)
    monkeypatch.setattr(
        run_mod,
        "reconcile_with_risk_snapshot",
        lambda *_: (SNAPSHOT, run_mod.RiskSnapshot(100_000_000, {}, 0, frozenset())),
    )
    monkeypatch.setattr(run_mod, "RiskEngine", lambda *_: risk)
    monkeypatch.setattr(run_mod, "scan_weather", scanner)
    monkeypatch.setattr(run_mod, "evaluate_candidate", lambda *_args, **_kwargs: collector_evaluation())
    monkeypatch.setattr(run_mod, "execute_demo_order", execute_order)
    monkeypatch.setattr(run_mod, "utc_now", lambda: NOW)

    assert run_mod.run_once(settings) == 0

    scanner.assert_called_once()
    assert Journal(settings.db_path).candidate_evaluation_count() == 1
    execute_order.assert_not_called()
    assert risk.check.call_count == 0


def test_collector_never_executes_when_an_evaluation_is_accidentally_allowed(monkeypatch, tmp_path):
    settings = collector_settings(tmp_path)
    client = reconciled_client()
    execute_order = MagicMock()

    monkeypatch.setattr(run_mod, "KalshiClient", lambda *_: client)
    monkeypatch.setattr(
        run_mod,
        "reconcile_with_risk_snapshot",
        lambda *_: (SNAPSHOT, run_mod.RiskSnapshot(100_000_000, {}, 0, frozenset())),
    )
    monkeypatch.setattr(run_mod, "scan_weather", lambda *_, **__: [candidate()])
    monkeypatch.setattr(
        run_mod,
        "evaluate_candidate",
        lambda *_args, **_kwargs: EligibilityResult(
            True, "unexpectedly allowed", side="buy_yes", passive_price_microcents=400_000,
        ),
    )
    monkeypatch.setattr(run_mod, "execute_demo_order", execute_order)
    monkeypatch.setattr(run_mod, "utc_now", lambda: NOW)

    assert run_mod.run_once(settings) == 0

    execute_order.assert_not_called()


def test_halted_demo_order_run_does_not_scan_or_submit(monkeypatch, tmp_path):
    settings = replace(collector_settings(tmp_path), mode="demo_order")
    client = reconciled_client()
    risk = MagicMock()
    risk.pre_run_check.return_value = (False, "permanent halt: drawdown")
    scanner = MagicMock()
    execute_order = MagicMock()

    monkeypatch.setattr(run_mod, "KalshiClient", lambda *_: client)
    monkeypatch.setattr(
        run_mod,
        "reconcile_with_risk_snapshot",
        lambda *_: (SNAPSHOT, run_mod.RiskSnapshot(100_000_000, {}, 0, frozenset())),
    )
    monkeypatch.setattr(run_mod, "RiskEngine", lambda *_: risk)
    monkeypatch.setattr(run_mod, "scan_weather", scanner)
    monkeypatch.setattr(run_mod, "execute_demo_order", execute_order)

    assert run_mod.run_once(settings) == 0

    scanner.assert_not_called()
    execute_order.assert_not_called()
    assert Journal(settings.db_path).candidate_evaluation_count() == 0


def test_collector_sample_resolves_into_the_next_calibration_history_without_writes(monkeypatch, tmp_path):
    settings = collector_settings(tmp_path)
    client = reconciled_client()
    monkeypatch.setattr(run_mod, "KalshiClient", lambda *_: client)
    monkeypatch.setattr(
        run_mod, "reconcile_with_risk_snapshot",
        lambda *_: (SNAPSHOT, run_mod.RiskSnapshot(100_000_000, {}, 0, frozenset())),
    )
    monkeypatch.setattr(run_mod, "scan_weather", lambda *_, **__: [candidate()])
    monkeypatch.setattr(run_mod, "evaluate_candidate", lambda *_args, **_kwargs: collector_evaluation())
    monkeypatch.setattr(run_mod, "utc_now", lambda: NOW)

    assert run_mod.run_once(settings) == 0
    journal = Journal(settings.db_path)
    assert len(journal.weather_observations()) == 1

    def resolve_from_canonical_source(journal, now, session):
        pending = journal.unresolved_weather_observations_before(now)
        for observation in pending:
            journal.resolve_weather_observation(observation, 82)
        return len(pending)

    monkeypatch.setattr(run_mod, "resolve_pending_weather_observations", resolve_from_canonical_source)
    monkeypatch.setattr(run_mod, "scan_weather", lambda *_, **__: [])
    monkeypatch.setattr(run_mod, "utc_now", lambda: datetime(2026, 7, 13, 20, tzinfo=timezone.utc))

    assert run_mod.run_once(settings) == 0
    history = journal.observations_for("KMDW", 2)
    assert history[0].final_reported_high == 82
    assert history[0].final_yes_outcome is True
    client.create_passive_order.assert_not_called()
    client.create_order.assert_not_called()
    client.cancel_order.assert_not_called()


def test_demo_collector_cycle_records_current_v2_state_without_writes(monkeypatch, tmp_path):
    settings = collector_settings(tmp_path)
    client = current_v2_collector_client()
    monkeypatch.setattr(run_mod, "KalshiClient", lambda *_: client)
    monkeypatch.setattr(run_mod, "scan_weather", lambda *_, **__: [])
    monkeypatch.setattr(journal_mod, "_now", lambda: "2026-07-10T20:00:00+00:00")

    assert run_mod.run_once(settings) == 0

    journal = Journal(settings.db_path)
    assert journal.count_rows("portfolio_snapshots") == 2
    assert journal.count_rows("exchange_orders") == 1
    assert journal.count_rows("fills") == 1
    assert journal.count_rows("settlements") == 1
    assert "Conservative open-position value: $0.45" in daily_report(journal, "2026-07-10")
    assert "Settled net P&L: $0.59" in daily_report(journal, "2026-07-10")
    client.create_passive_order.assert_not_called()
    client.create_order.assert_not_called()
    client.cancel_order.assert_not_called()


def test_risk_snapshot_uses_reconciled_exchange_state(monkeypatch, tmp_path):
    settings = collector_settings(tmp_path)
    client = reconciled_client()
    client.get_portfolio_state.return_value = PortfolioState(100_000_000, 0, ())
    monkeypatch.setattr(run_mod, "KalshiClient", lambda *_: client)
    monkeypatch.setattr(
        run_mod,
        "reconcile_with_risk_snapshot",
        lambda *_: (SNAPSHOT, run_mod.RiskSnapshot(100_000_000, {}, 0, frozenset())),
    )
    monkeypatch.setattr(run_mod, "scan_weather", lambda *_, **__: [])

    assert run_mod.run_once(settings) == 0

    assert client.get_portfolio_state.call_count == 0
    assert client.get_resting_orders.call_count == 0


def test_demo_submission_uses_a_reconciliation_immediately_before_risk_check(monkeypatch, tmp_path):
    settings = replace(collector_settings(tmp_path), mode="demo_order")
    client = reconciled_client()
    initial = run_mod.RiskSnapshot(100_000_000, {}, 0, frozenset())
    refreshed = run_mod.RiskSnapshot(97_450_000, {"T": 100}, 2_550_000, frozenset({"T"}))
    reconciliations = iter(((SNAPSHOT, initial), (SNAPSHOT, refreshed), (SNAPSHOT, refreshed), (SNAPSHOT, refreshed)))
    risk = MagicMock()
    risk.pre_run_check.return_value = (True, "ok")
    risk.check.return_value = (True, "ok")
    submitted = MagicMock()
    monkeypatch.setattr(run_mod, "KalshiClient", lambda *_: client)
    monkeypatch.setattr(run_mod, "reconcile_with_risk_snapshot", lambda *_: next(reconciliations))
    monkeypatch.setattr(run_mod, "RiskEngine", lambda *_: risk)
    monkeypatch.setattr(run_mod, "scan_weather", lambda *_, **__: [candidate()])
    monkeypatch.setattr(Journal, "observations_for", lambda *_: ())
    monkeypatch.setattr(
        run_mod,
        "evaluate_candidate",
        lambda *_args, **_kwargs: EligibilityResult(
            True, "eligible for one demo order", side="buy_yes", passive_price_microcents=400_000,
        ),
    )
    monkeypatch.setattr(run_mod, "execute_demo_order", lambda *_: submitted)

    assert run_mod.run_once(settings) == 0

    assert risk.check.call_args.args[-1] == refreshed


def test_report_command_never_constructs_a_client(monkeypatch, tmp_path):
    settings = collector_settings(tmp_path)
    monkeypatch.setattr(run_mod.Settings, "load", lambda: settings)
    monkeypatch.setattr(run_mod, "utc_now", lambda: NOW)
    monkeypatch.setattr(
        run_mod,
        "KalshiClient",
        lambda *_: (_ for _ in ()).throw(AssertionError("report must be read-only")),
    )

    assert run_mod.main(["--report"]) == 0


def test_observation_history_is_limited_to_the_station_and_calendar_lead_bucket(tmp_path):
    journal = Journal(tmp_path / "journal.db")
    issued_at = datetime(2026, 7, 10, 9, tzinfo=timezone.utc)
    matching = WeatherObservation(
        station="KMDW", target_date=date(2026, 7, 12), forecast_issued_at=issued_at,
        forecast_high=80, model_probability=None, candidate_ticker="matching",
        rule_text_hash="a", strike=GreaterThan(80), final_reported_high=81,
        final_yes_outcome=True,
    )
    other_station = WeatherObservation(
        station="KNYC", target_date=date(2026, 7, 12), forecast_issued_at=issued_at,
        forecast_high=80, model_probability=None, candidate_ticker="other-station",
        rule_text_hash="a", strike=GreaterThan(80), final_reported_high=81,
        final_yes_outcome=True,
    )
    other_lead = WeatherObservation(
        station="KMDW", target_date=date(2026, 7, 13), forecast_issued_at=issued_at,
        forecast_high=80, model_probability=None, candidate_ticker="other-lead",
        rule_text_hash="a", strike=GreaterThan(80), final_reported_high=81,
        final_yes_outcome=True,
    )
    for observation in (matching, other_station, other_lead):
        journal.record_weather_observation(observation)

    assert [row.candidate_ticker for row in journal.observations_for("KMDW", 2)] == ["matching"]
