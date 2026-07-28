from datetime import date
from unittest.mock import MagicMock

from kalshi_bot.executor import execute_demo_order
from kalshi_bot.domain import ExchangeOrder
from kalshi_bot.evaluation import CandidateEvaluation
from kalshi_bot.journal import Journal
from kalshi_bot.risk import RiskSnapshot


def empty_snapshot():
    return RiskSnapshot(
        equity_microcents=100_000_000,
        signed_positions_hundredths={},
        reserved_microcents=0,
        resting_tickers=frozenset(),
    )


def evaluation(*, allowed: bool = True, intent: str | None = "buy_yes") -> CandidateEvaluation:
    return CandidateEvaluation(
        candidate_ticker="KXHIGHCHI-26JUL12-T80",
        station="KMDW",
        target_date=date(2026, 7, 12),
        model_probability=None,
        side=intent,
        passive_price_microcents=400_000 if intent else None,
        net_edge_microcents=10_000 if intent else None,
        yes_bids=((400_000, 100),),
        yes_asks=((420_000, 100),),
        allowed=allowed,
        reason="eligible for one demo order" if allowed else "collector mode",
    )


def submitted_order() -> ExchangeOrder:
    return ExchangeOrder(
        order_id="order-1",
        client_order_id="client-1",
        ticker="KXHIGHCHI-26JUL12-T80",
        side="yes",
        action="buy",
        book_side="bid",
        status="resting",
        yes_price_microcents=400_000,
        no_price_microcents=600_000,
        filled_count_hundredths=0,
        remaining_count_hundredths=100,
        initial_count_hundredths=100,
        taker_fill_cost_microcents=0,
        maker_fill_cost_microcents=0,
        taker_fees_microcents=0,
        maker_fees_microcents=0,
        created_time="2026-07-12T00:00:00Z",
        last_update_time="2026-07-12T00:00:00Z",
    )


def settings(mode: str) -> MagicMock:
    configured = MagicMock()
    configured.mode = mode
    return configured


def test_demo_executor_public_api_is_available():
    assert execute_demo_order is not None


def test_collector_mode_never_calls_create_order_even_if_evaluation_is_mistakenly_allowed(tmp_path):
    client = MagicMock()
    configured = settings("collector")

    result = execute_demo_order(
        evaluation(), empty_snapshot(), configured, client, Journal(tmp_path / "journal.db")
    )

    assert result is None
    configured.require_demo_write.assert_not_called()
    client.create_passive_order.assert_not_called()


def test_rejected_evaluation_never_calls_create_order(tmp_path):
    client = MagicMock()
    configured = settings("demo_order")

    result = execute_demo_order(
        evaluation(allowed=False), empty_snapshot(), configured, client, Journal(tmp_path / "journal.db")
    )

    assert result is None
    configured.require_demo_write.assert_not_called()
    client.create_passive_order.assert_not_called()


def test_resting_ticker_prevents_a_duplicate_order(tmp_path):
    client = MagicMock()
    configured = settings("demo_order")
    snapshot = RiskSnapshot(
        equity_microcents=100_000_000,
        signed_positions_hundredths={},
        reserved_microcents=0,
        resting_tickers=frozenset({"KXHIGHCHI-26JUL12-T80"}),
    )

    result = execute_demo_order(
        evaluation(), snapshot, configured, client, Journal(tmp_path / "journal.db")
    )

    assert result is None
    configured.require_demo_write.assert_not_called()
    client.create_passive_order.assert_not_called()


def test_demo_executor_submits_exactly_one_passive_contract_and_records_exchange_order(tmp_path):
    journal = Journal(tmp_path / "journal.db")
    client = MagicMock()
    client.create_passive_order.return_value = submitted_order()
    configured = settings("demo_order")

    result = execute_demo_order(evaluation(), empty_snapshot(), configured, client, journal)

    assert result == submitted_order()
    configured.require_demo_write.assert_called_once_with()
    client.create_passive_order.assert_called_once()
    assert client.create_passive_order.call_args.kwargs == {
        "intent": "buy_yes",
        "ticker": "KXHIGHCHI-26JUL12-T80",
        "count_hundredths": 100,
        "limit_price_microcents": 400_000,
        "client_order_id": client.create_passive_order.call_args.kwargs["client_order_id"],
        "reduce_only": False,
    }
    assert journal.count_rows("exchange_orders") == 1
    assert journal.count_rows("decisions") == 0


def test_reduce_intent_sets_exchange_reduce_only(tmp_path):
    client = MagicMock()
    client.create_passive_order.return_value = submitted_order()

    execute_demo_order(evaluation(intent="reduce_no"), empty_snapshot(), settings("demo_order"), client,
                       Journal(tmp_path / "journal.db"))

    assert client.create_passive_order.call_args.kwargs["reduce_only"] is True
