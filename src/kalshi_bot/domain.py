"""Immutable, fixed-point representations of Kalshi V2 exchange records."""

from dataclasses import dataclass
from decimal import Decimal
from typing import Any, Iterable, Mapping


MICROCENTS_PER_DOLLAR = 1_000_000
HUNDREDTHS_PER_CONTRACT = 100
MICROCENTS_PER_CENT = 10_000


def dollars_to_microcents(value: str | Decimal | int) -> int:
    """Convert an API dollar value to integer microcents without using float."""
    return int((Decimal(str(value)) * MICROCENTS_PER_DOLLAR).to_integral_exact())


def fp_to_hundredths(value: str | Decimal | int) -> int:
    """Convert an API fixed-point contract count to integer hundredths."""
    return int((Decimal(str(value)) * HUNDREDTHS_PER_CONTRACT).to_integral_exact())


def _required(raw: Mapping[str, Any], *fields: str) -> tuple[Any, ...]:
    for field in fields:
        if field not in raw:
            raise ValueError(f"missing required field: {field}")
    return tuple(raw[field] for field in fields)


@dataclass(frozen=True)
class MarketPosition:
    ticker: str
    signed_contract_hundredths: int
    market_exposure_microcents: int
    realized_pnl_microcents: int
    fees_paid_microcents: int

    @classmethod
    def from_api(cls, raw: Mapping[str, Any]) -> "MarketPosition":
        ticker, position, exposure, realized_pnl, fees_paid = _required(
            raw,
            "ticker",
            "position_fp",
            "market_exposure_dollars",
            "realized_pnl_dollars",
            "fees_paid_dollars",
        )
        return cls(
            ticker=str(ticker),
            signed_contract_hundredths=fp_to_hundredths(position),
            market_exposure_microcents=dollars_to_microcents(exposure),
            realized_pnl_microcents=dollars_to_microcents(realized_pnl),
            fees_paid_microcents=dollars_to_microcents(fees_paid),
        )


@dataclass(frozen=True)
class ExchangeOrder:
    order_id: str
    client_order_id: str
    ticker: str
    side: str
    action: str
    book_side: str
    status: str
    yes_price_microcents: int
    no_price_microcents: int
    filled_count_hundredths: int
    remaining_count_hundredths: int
    initial_count_hundredths: int
    taker_fill_cost_microcents: int
    maker_fill_cost_microcents: int
    taker_fees_microcents: int
    maker_fees_microcents: int
    created_time: str
    last_update_time: str

    @classmethod
    def from_api(cls, raw: Mapping[str, Any]) -> "ExchangeOrder":
        values = _required(
            raw,
            "order_id",
            "client_order_id",
            "ticker",
            "side",
            "action",
            "book_side",
            "status",
            "yes_price_dollars",
            "no_price_dollars",
            "fill_count_fp",
            "remaining_count_fp",
            "initial_count_fp",
            "taker_fill_cost_dollars",
            "maker_fill_cost_dollars",
            "taker_fees_dollars",
            "maker_fees_dollars",
            "created_time",
            "last_update_time",
        )
        (
            order_id,
            client_order_id,
            ticker,
            side,
            action,
            book_side,
            status,
            yes_price,
            no_price,
            fill_count,
            remaining_count,
            initial_count,
            taker_fill_cost,
            maker_fill_cost,
            taker_fees,
            maker_fees,
            created_time,
            last_update_time,
        ) = values
        return cls(
            order_id=str(order_id),
            client_order_id=str(client_order_id),
            ticker=str(ticker),
            side=str(side),
            action=str(action),
            book_side=str(book_side),
            status=str(status),
            yes_price_microcents=dollars_to_microcents(yes_price),
            no_price_microcents=dollars_to_microcents(no_price),
            filled_count_hundredths=fp_to_hundredths(fill_count),
            remaining_count_hundredths=fp_to_hundredths(remaining_count),
            initial_count_hundredths=fp_to_hundredths(initial_count),
            taker_fill_cost_microcents=dollars_to_microcents(taker_fill_cost),
            maker_fill_cost_microcents=dollars_to_microcents(maker_fill_cost),
            taker_fees_microcents=dollars_to_microcents(taker_fees),
            maker_fees_microcents=dollars_to_microcents(maker_fees),
            created_time=str(created_time),
            last_update_time=str(last_update_time),
        )


@dataclass(frozen=True)
class ExchangeFill:
    fill_id: str
    order_id: str
    ticker: str
    side: str
    action: str
    book_side: str
    count_hundredths: int
    yes_price_microcents: int
    no_price_microcents: int
    is_taker: bool
    fee_microcents: int
    created_time: str

    @classmethod
    def from_api(cls, raw: Mapping[str, Any]) -> "ExchangeFill":
        values = _required(
            raw,
            "fill_id",
            "order_id",
            "ticker",
            "side",
            "action",
            "book_side",
            "count_fp",
            "yes_price_dollars",
            "no_price_dollars",
            "is_taker",
            "fee_cost",
            "created_time",
        )
        (
            fill_id,
            order_id,
            ticker,
            side,
            action,
            book_side,
            count,
            yes_price,
            no_price,
            is_taker,
            fee_cost,
            created_time,
        ) = values
        return cls(
            fill_id=str(fill_id),
            order_id=str(order_id),
            ticker=str(ticker),
            side=str(side),
            action=str(action),
            book_side=str(book_side),
            count_hundredths=fp_to_hundredths(count),
            yes_price_microcents=dollars_to_microcents(yes_price),
            no_price_microcents=dollars_to_microcents(no_price),
            is_taker=bool(is_taker),
            fee_microcents=dollars_to_microcents(fee_cost),
            created_time=str(created_time),
        )


@dataclass(frozen=True)
class ExchangeSettlement:
    ticker: str
    market_result: str
    yes_count_hundredths: int
    yes_total_cost_microcents: int
    no_count_hundredths: int
    no_total_cost_microcents: int
    revenue_microcents: int
    fee_microcents: int
    settlement_value_microcents: int
    settled_time: str

    @classmethod
    def from_api(cls, raw: Mapping[str, Any]) -> "ExchangeSettlement":
        values = _required(
            raw,
            "ticker",
            "market_result",
            "yes_count_fp",
            "yes_total_cost_dollars",
            "no_count_fp",
            "no_total_cost_dollars",
            "revenue",
            "fee_cost",
            "value",
            "settled_time",
        )
        (
            ticker,
            market_result,
            yes_count,
            yes_total_cost,
            no_count,
            no_total_cost,
            revenue,
            fee_cost,
            value,
            settled_time,
        ) = values
        return cls(
            ticker=str(ticker),
            market_result=str(market_result),
            yes_count_hundredths=fp_to_hundredths(yes_count),
            yes_total_cost_microcents=dollars_to_microcents(yes_total_cost),
            no_count_hundredths=fp_to_hundredths(no_count),
            no_total_cost_microcents=dollars_to_microcents(no_total_cost),
            revenue_microcents=int(revenue) * MICROCENTS_PER_CENT,
            fee_microcents=dollars_to_microcents(fee_cost),
            settlement_value_microcents=int(value) * MICROCENTS_PER_CENT,
            settled_time=str(settled_time),
        )


@dataclass(frozen=True)
class PortfolioState:
    available_balance_microcents: int
    reported_position_value_microcents: int
    positions: tuple[MarketPosition, ...]

    @classmethod
    def from_api(
        cls,
        balance: Mapping[str, Any],
        positions: Iterable[Mapping[str, Any]],
    ) -> "PortfolioState":
        available_balance, reported_position_value = _required(
            balance, "balance", "portfolio_value"
        )
        return cls(
            available_balance_microcents=int(available_balance) * MICROCENTS_PER_CENT,
            reported_position_value_microcents=(
                int(reported_position_value) * MICROCENTS_PER_CENT
            ),
            positions=tuple(MarketPosition.from_api(position) for position in positions),
        )
