from decimal import Decimal

import pytest

from kalshi_bot.domain import (
    ExchangeFill,
    ExchangeOrder,
    ExchangeSettlement,
    MarketPosition,
    PortfolioState,
    dollars_to_microcents,
    fp_to_hundredths,
)


def test_dollars_to_microcents_preserves_six_decimal_places():
    assert dollars_to_microcents("29.500000") == 29_500_000
    assert dollars_to_microcents("0.000001") == 1
    assert dollars_to_microcents(Decimal("-0.125001")) == -125_001


def test_fp_to_hundredths_preserves_fractional_contracts():
    assert fp_to_hundredths("10.00") == 1_000
    assert fp_to_hundredths("-0.25") == -25


def test_market_position_reads_current_v2_payload():
    position = MarketPosition.from_api({
        "ticker": "KXHIGHNY-26JUL10-T87",
        "position_fp": "-50.00",
        "market_exposure_dollars": "29.500000",
        "realized_pnl_dollars": "0.000000",
        "fees_paid_dollars": "0.000000",
    })

    assert position.signed_contract_hundredths == -5_000
    assert position.market_exposure_microcents == 29_500_000


def test_exchange_order_reads_current_v2_payload():
    order = ExchangeOrder.from_api({
        "order_id": "order-1",
        "client_order_id": "client-1",
        "ticker": "KXHIGHNY-26JUL10-T87",
        "side": "yes",
        "action": "buy",
        "book_side": "bid",
        "status": "partially_filled",
        "yes_price_dollars": "0.295000",
        "no_price_dollars": "0.705000",
        "fill_count_fp": "1.25",
        "remaining_count_fp": "0.75",
        "initial_count_fp": "2.00",
        "taker_fill_cost_dollars": "0.368750",
        "maker_fill_cost_dollars": "0.000000",
        "taker_fees_dollars": "0.010000",
        "maker_fees_dollars": "0.000000",
        "created_time": "2026-07-10T01:02:03Z",
        "last_update_time": "2026-07-10T01:03:04Z",
    })

    assert order.initial_count_hundredths == 200
    assert order.filled_count_hundredths == 125
    assert order.yes_price_microcents == 295_000
    assert order.taker_fees_microcents == 10_000


def test_exchange_fill_reads_current_v2_payload():
    fill = ExchangeFill.from_api({
        "fill_id": "fill-1",
        "order_id": "order-1",
        "ticker": "KXHIGHNY-26JUL10-T87",
        "side": "yes",
        "action": "buy",
        "book_side": "bid",
        "count_fp": "1.25",
        "yes_price_dollars": "0.295000",
        "no_price_dollars": "0.705000",
        "is_taker": True,
        "fee_cost": "0.010000",
        "created_time": "2026-07-10T01:02:03Z",
    })

    assert fill.count_hundredths == 125
    assert fill.no_price_microcents == 705_000
    assert fill.fee_microcents == 10_000


def test_exchange_settlement_reads_current_v2_payload():
    settlement = ExchangeSettlement.from_api({
        "ticker": "KXHIGHNY-26JUL10-T87",
        "market_result": "yes",
        "yes_count_fp": "1.25",
        "yes_total_cost_dollars": "0.368750",
        "no_count_fp": "0.00",
        "no_total_cost_dollars": "0.000000",
        "revenue": 125,
        "fee_cost": "0.010000",
        "value": 125,
        "settled_time": "2026-07-11T01:02:03Z",
    })

    assert settlement.yes_count_hundredths == 125
    assert settlement.yes_total_cost_microcents == 368_750
    assert settlement.revenue_microcents == 1_250_000


@pytest.mark.parametrize(
    ("record", "raw", "missing_field"),
    [
        (MarketPosition, {"ticker": "T"}, "position_fp"),
        (ExchangeOrder, {"order_id": "o"}, "client_order_id"),
        (ExchangeFill, {"fill_id": "f"}, "order_id"),
        (ExchangeSettlement, {"ticker": "T"}, "market_result"),
    ],
)
def test_records_reject_missing_current_v2_fields(record, raw, missing_field):
    with pytest.raises(ValueError, match=missing_field):
        record.from_api(raw)


def test_records_are_immutable_and_portfolio_state_uses_microcents():
    position = MarketPosition("T", 100, 200_000, 0, 0)
    state = PortfolioState(953_470_000, 21_330_000, (position,))

    assert state.positions == (position,)
    with pytest.raises(AttributeError):
        position.ticker = "other"
