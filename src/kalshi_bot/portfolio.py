"""Conservative, fixed-point valuation for the demo portfolio."""

from dataclasses import dataclass
from typing import Iterable

from .domain import ExchangeOrder, MarketPosition, MICROCENTS_PER_DOLLAR


@dataclass(frozen=True)
class BookLevel:
    price_microcents: int
    count_hundredths: int


def _levels(levels: Iterable[BookLevel | tuple[int, int]]) -> tuple[BookLevel, ...]:
    return tuple(
        level if isinstance(level, BookLevel) else BookLevel(*level)
        for level in levels
    )


@dataclass(frozen=True)
class OrderBook:
    ticker: str
    yes_bids: tuple[BookLevel | tuple[int, int], ...]
    yes_asks: tuple[BookLevel | tuple[int, int], ...]

    def __post_init__(self) -> None:
        object.__setattr__(self, "yes_bids", _levels(self.yes_bids))
        object.__setattr__(self, "yes_asks", _levels(self.yes_asks))


@dataclass(frozen=True)
class CalculatedSnapshot:
    available_balance_microcents: int
    conservative_position_value_microcents: int
    reported_position_value_microcents: int
    open_order_reserve_microcents: int
    account_equity_microcents: int


def mark_position(position: MarketPosition, book: OrderBook) -> int:
    """Return the executable liquidation value of a signed YES position."""
    qty = abs(position.signed_contract_hundredths)
    if position.signed_contract_hundredths > 0:
        if not book.yes_bids:
            return 0
        return book.yes_bids[0].price_microcents * qty // 100
    if position.signed_contract_hundredths < 0:
        if not book.yes_asks:
            return -(qty * MICROCENTS_PER_DOLLAR // 100)
        return -(book.yes_asks[0].price_microcents * qty // 100)
    return 0


def _estimated_fee_microcents(order: ExchangeOrder) -> int:
    """Apply the existing Kalshi fee formula, conservatively rounded to cents."""
    quantity = order.remaining_count_hundredths
    price = order.yes_price_microcents
    numerator = 7 * quantity * price * (MICROCENTS_PER_DOLLAR - price)
    denominator = 10_000 * MICROCENTS_PER_DOLLAR
    cents = (numerator + denominator * 10_000 - 1) // (denominator * 10_000)
    return cents * 10_000


def open_order_reserve_microcents(orders: Iterable[ExchangeOrder]) -> int:
    """Reserve maximum collateral plus fees for every resting order.

    Task 4 has no signed economic-intent/inventory model yet, so reductions are
    intentionally reserved as if they could require a full-dollar collateral.
    """
    return sum(
        order.remaining_count_hundredths * MICROCENTS_PER_DOLLAR // 100
        + _estimated_fee_microcents(order)
        for order in orders
    )


def calculate_snapshot(
    available_balance_microcents: int,
    reported_position_value_microcents: int,
    marks_microcents: Iterable[int],
    resting_orders: Iterable[ExchangeOrder],
) -> CalculatedSnapshot:
    marks = sum(marks_microcents)
    reserve = open_order_reserve_microcents(resting_orders)
    return CalculatedSnapshot(
        available_balance_microcents=available_balance_microcents,
        conservative_position_value_microcents=marks,
        reported_position_value_microcents=reported_position_value_microcents,
        open_order_reserve_microcents=reserve,
        account_equity_microcents=available_balance_microcents + marks - reserve,
    )
