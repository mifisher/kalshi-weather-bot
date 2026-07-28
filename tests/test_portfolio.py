from kalshi_bot.domain import ExchangeOrder, MarketPosition
from kalshi_bot.portfolio import (
    CalculatedSnapshot,
    OrderBook,
    calculate_snapshot,
    mark_position,
)


def _order(*, action: str = "buy", remaining_count_hundredths: int = 250,
           yes_price_microcents: int = 500_000) -> ExchangeOrder:
    return ExchangeOrder(
        order_id="order-1",
        client_order_id="client-1",
        ticker="T",
        side="yes",
        action=action,
        book_side="bid",
        status="resting",
        yes_price_microcents=yes_price_microcents,
        no_price_microcents=1_000_000 - yes_price_microcents,
        filled_count_hundredths=50,
        remaining_count_hundredths=remaining_count_hundredths,
        initial_count_hundredths=300,
        taker_fill_cost_microcents=0,
        maker_fill_cost_microcents=0,
        taker_fees_microcents=0,
        maker_fees_microcents=0,
        created_time="2026-07-11T01:02:03Z",
        last_update_time="2026-07-11T01:02:03Z",
    )


def test_positive_yes_position_marks_at_yes_bid():
    position = MarketPosition("T", 5_000, 29_500_000, 0, 0)
    book = OrderBook(ticker="T", yes_bids=((20_000, 10_000),), yes_asks=())

    assert mark_position(position, book) == 1_000_000


def test_negative_yes_position_marks_at_yes_ask_as_a_liability():
    position = MarketPosition("T", -5_000, 29_500_000, 0, 0)
    book = OrderBook(
        ticker="T",
        yes_bids=((20_000, 10_000),),
        yes_asks=((980_000, 10_000),),
    )

    assert mark_position(position, book) == -49_000_000


def test_negative_position_without_yes_ask_marks_maximum_liability():
    position = MarketPosition("T", -250, 0, 0, 0)
    book = OrderBook(ticker="T", yes_bids=(), yes_asks=())

    assert mark_position(position, book) == -2_500_000


def test_snapshot_reserves_each_resting_order_from_its_remaining_fixed_point_count():
    snapshot = calculate_snapshot(
        available_balance_microcents=100_000_000,
        reported_position_value_microcents=7_000_000,
        marks_microcents=(5_000_000,),
        resting_orders=(_order(),),
    )

    # 2.50 contracts of worst-case collateral plus ceil(4.375c) = 5c fee.
    assert snapshot.open_order_reserve_microcents == 2_550_000
    assert snapshot.account_equity_microcents == 102_450_000


def test_snapshot_reserves_reductions_conservatively_until_signed_intent_is_available():
    snapshot = calculate_snapshot(
        available_balance_microcents=100_000_000,
        reported_position_value_microcents=0,
        marks_microcents=(),
        resting_orders=(_order(action="sell"),),
    )

    assert snapshot.open_order_reserve_microcents == 2_550_000
    assert snapshot.account_equity_microcents == 97_450_000
