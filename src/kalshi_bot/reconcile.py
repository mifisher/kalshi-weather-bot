"""Reconcile demo-exchange portfolio state into the local SQLite journal."""

from collections.abc import Mapping

from .domain import MICROCENTS_PER_DOLLAR
from .journal import Journal
from .kalshi_client import KalshiClient
from .portfolio import CalculatedSnapshot, OrderBook, calculate_snapshot, mark_position
from .risk import RiskSnapshot


def _order_id(resting_order: Mapping[str, object] | object) -> str:
    if isinstance(resting_order, Mapping):
        return str(resting_order["order_id"])
    return str(resting_order.order_id)


def _order_book(ticker: str, raw_book: dict[str, list[tuple[int, int]]]) -> OrderBook:
    """Convert V2 YES/NO bids to executable YES bids and asks."""
    yes_bids = tuple(raw_book.get("yes", ()))
    yes_asks = tuple(
        (MICROCENTS_PER_DOLLAR - price_microcents, count_hundredths)
        for price_microcents, count_hundredths in raw_book.get("no", ())
    )
    return OrderBook(ticker=ticker, yes_bids=yes_bids, yes_asks=yes_asks)


def _reconcile(client: KalshiClient, journal: Journal) -> tuple[CalculatedSnapshot, RiskSnapshot]:
    state = client.get_portfolio_state()
    books = {
        position.ticker: _order_book(
            position.ticker, client.get_orderbook(position.ticker, depth=1)
        )
        for position in state.positions
    }
    resting_orders = tuple(
        client.get_order(_order_id(resting_order))
        for resting_order in client.get_resting_orders()
    )
    fills = tuple(client.get_fills())
    settlements = tuple(client.get_settlements())

    for order in resting_orders:
        journal.upsert_exchange_order(order)
    for fill in fills:
        journal.upsert_fill(fill)
    for settlement in settlements:
        journal.upsert_settlement(settlement)

    snapshot = calculate_snapshot(
        available_balance_microcents=state.available_balance_microcents,
        reported_position_value_microcents=state.reported_position_value_microcents,
        marks_microcents=(
            mark_position(position, books[position.ticker])
            for position in state.positions
        ),
        resting_orders=resting_orders,
    )
    journal.record_portfolio_snapshot(snapshot)
    return snapshot, RiskSnapshot(
        equity_microcents=snapshot.account_equity_microcents,
        signed_positions_hundredths={
            position.ticker: position.signed_contract_hundredths
            for position in state.positions if position.signed_contract_hundredths
        },
        reserved_microcents=snapshot.open_order_reserve_microcents,
        resting_tickers=frozenset(order.ticker for order in resting_orders),
    )


def reconcile(client: KalshiClient, journal: Journal) -> CalculatedSnapshot:
    """Persist one exchange-truth reconciliation and return its valuation."""
    return _reconcile(client, journal)[0]


def reconcile_with_risk_snapshot(
    client: KalshiClient, journal: Journal
) -> tuple[CalculatedSnapshot, RiskSnapshot]:
    """Return valuation and risk input built from the same exchange reads."""
    return _reconcile(client, journal)
