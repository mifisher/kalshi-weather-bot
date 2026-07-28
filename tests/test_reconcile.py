from unittest.mock import MagicMock

import pytest

from kalshi_bot.domain import (
    ExchangeFill,
    ExchangeOrder,
    ExchangeSettlement,
    MarketPosition,
    PortfolioState,
)
from kalshi_bot.journal import Journal
from kalshi_bot.reconcile import reconcile, reconcile_with_risk_snapshot


ORDER = ExchangeOrder(
    order_id="order-1",
    client_order_id="client-1",
    ticker="T",
    side="yes",
    action="buy",
    book_side="bid",
    status="resting",
    yes_price_microcents=500_000,
    no_price_microcents=500_000,
    filled_count_hundredths=50,
    remaining_count_hundredths=250,
    initial_count_hundredths=300,
    taker_fill_cost_microcents=0,
    maker_fill_cost_microcents=0,
    taker_fees_microcents=0,
    maker_fees_microcents=0,
    created_time="2026-07-11T01:02:03Z",
    last_update_time="2026-07-11T01:02:03Z",
)
FILL = ExchangeFill(
    fill_id="fill-1",
    order_id="order-1",
    ticker="T",
    side="yes",
    action="buy",
    book_side="bid",
    count_hundredths=50,
    yes_price_microcents=500_000,
    no_price_microcents=500_000,
    is_taker=False,
    fee_microcents=0,
    created_time="2026-07-11T01:02:03Z",
)
SETTLEMENT = ExchangeSettlement(
    ticker="S",
    market_result="yes",
    yes_count_hundredths=100,
    yes_total_cost_microcents=500_000,
    no_count_hundredths=0,
    no_total_cost_microcents=0,
    revenue_microcents=1_000_000,
    fee_microcents=0,
    settlement_value_microcents=1_000_000,
    settled_time="2026-07-11T01:02:03Z",
)


@pytest.fixture
def client():
    client = MagicMock()
    client.get_portfolio_state.return_value = PortfolioState(
        available_balance_microcents=100_000_000,
        reported_position_value_microcents=7_000_000,
        positions=(MarketPosition("T", 100, 0, 0, 0),),
    )
    client.get_orderbook.return_value = {"yes": [(500_000, 10_000)], "no": []}
    client.get_resting_orders.return_value = [{"order_id": "order-1"}]
    client.get_order.return_value = ORDER
    client.get_fills.return_value = [FILL]
    client.get_settlements.return_value = [SETTLEMENT]
    return client


def test_reconcile_persists_authoritative_order_and_calculated_snapshot(tmp_path, client):
    journal = Journal(tmp_path / "journal.db")

    snapshot = reconcile(client, journal)

    assert snapshot.conservative_position_value_microcents == 500_000
    assert snapshot.open_order_reserve_microcents == 2_550_000
    assert snapshot.account_equity_microcents == 97_950_000
    assert snapshot.reported_position_value_microcents == 7_000_000
    assert journal.count_rows("exchange_orders") == 1
    assert journal.count_rows("portfolio_snapshots") == 1
    client.get_order.assert_called_once_with("order-1")


def test_reconcile_is_idempotent_for_same_fill_and_settlement(tmp_path, client):
    journal = Journal(tmp_path / "journal.db")

    reconcile(client, journal)
    reconcile(client, journal)

    assert journal.count_rows("fills") == 1
    assert journal.count_rows("settlements") == 1


def test_reconciliation_risk_snapshot_includes_a_newly_resting_order(tmp_path, client):
    journal = Journal(tmp_path / "journal.db")

    calculated, risk_snapshot = reconcile_with_risk_snapshot(client, journal)

    assert risk_snapshot.reserved_microcents == calculated.open_order_reserve_microcents
    assert risk_snapshot.reserved_microcents == 2_550_000
    assert risk_snapshot.signed_positions_hundredths == {"T": 100}
    assert risk_snapshot.resting_tickers == frozenset({"T"})
