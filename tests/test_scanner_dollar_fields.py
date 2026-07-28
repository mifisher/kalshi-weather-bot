from datetime import datetime, timezone
from unittest.mock import MagicMock, patch

from kalshi_bot import scanner


NYC_RULE = (
    "The highest temperature recorded at Central Park, New York according to "
    "the National Weather Service's Climatological Report (Daily)."
)


def dollars_market():
    """Market payload in the current API shape: *_dollars strings, volume_fp."""
    return {
        "ticker": "KXHIGHNY-26JUL11-T83",
        "title": "Will the high temp in NYC be >83?",
        "yes_bid_dollars": "0.2300", "yes_ask_dollars": "0.2500",
        "no_bid_dollars": "0.7500", "no_ask_dollars": "0.7700",
        "volume_fp": "5239.25",
        "close_time": "2026-07-12T04:59:00Z",
        "floor_strike": 83,
        "strike_type": "greater",
        "rules_primary": NYC_RULE,
    }


@patch("kalshi_bot.scanner.get_target_day_forecast")
def test_dollar_string_prices_normalized_to_cents(mock_forecast):
    now = datetime(2026, 7, 10, 20, tzinfo=timezone.utc)
    mock_forecast.return_value = MagicMock(high_fahrenheit=85, issued_at=now)
    client = MagicMock()
    client.get_markets.return_value = [dollars_market()]
    client.get_market.return_value = dollars_market()
    out = scanner.scan_weather(client, MagicMock(), now)
    assert len(out) == 1
    c = out[0]
    assert c.yes_bid == 23 and c.yes_ask == 25
    assert c.no_bid == 75 and c.no_ask == 77
    assert c.volume == 5239.25
    # forecast 85 vs ">83" (i.e. >=84): prob ~0.63, yes at 25c is a big edge
    assert c.model_prob > 0.6
    assert c.edge_yes_cents > 30


def test_legacy_int_fields_still_work():
    m = {"ticker": "T", "yes_bid": 23, "yes_ask": 25, "no_bid": 75, "no_ask": 77,
         "volume": 100, "close_time": "x", "floor_strike": None, "cap_strike": None}
    c = scanner._base_candidate(m, "watch")
    assert c["yes_ask"] == 25 and c["volume"] == 100.0
