from datetime import datetime, timezone
from unittest.mock import MagicMock, patch

from kalshi_bot import scanner


NOW = datetime(2026, 7, 10, 20, tzinfo=timezone.utc)
NYC_RULE = (
    "The highest temperature recorded at Central Park, New York according to "
    "the National Weather Service's Climatological Report (Daily)."
)
NYC_LIVE_STYLE_RULE = (
    "Resolution source: This market resolves according to the Daily Climate "
    "Report issued by the National Weather Service for Central Park, New York."
)


def market(ticker, yes_ask=45, no_ask=57, floor=None, cap=None, volume=100):
    return {"ticker": ticker, "title": ticker, "yes_bid": yes_ask - 2,
            "yes_ask": yes_ask, "no_bid": no_ask - 2, "no_ask": no_ask,
            "volume": volume, "close_time": "2026-07-12T05:59:00Z",
            "floor_strike": floor, "cap_strike": cap,
            "rules_primary": NYC_RULE}


def _client(series_map):
    client = MagicMock()
    client.get_markets.side_effect = (
        lambda series_ticker, status: series_map.get(series_ticker, []))
    client.get_market.side_effect = lambda ticker: next(
        market
        for markets in series_map.values()
        for market in markets
        if market["ticker"] == ticker
    )
    return client


@patch("kalshi_bot.scanner.get_target_day_forecast")
def test_weather_scan_validates_the_authoritative_v2_market_rule(mock_forecast):
    """The market list is not a trusted substitute for the V2 market record."""
    mock_forecast.return_value = MagicMock(high_fahrenheit=85, issued_at=NOW)
    listed = market("KXHIGHNY-26JUL11-T90", floor=90)
    listed["rules_primary"] = "summary text that must not authorize a trade"
    client = _client({"KXHIGHNY": [listed]})
    full = dict(listed, rules_primary=NYC_LIVE_STYLE_RULE)
    client.get_market.side_effect = None
    client.get_market.return_value = full

    assert len(scanner.scan_weather(client, MagicMock(), NOW)) == 1
    client.get_market.assert_called_once_with("KXHIGHNY-26JUL11-T90")


@patch("kalshi_bot.scanner.get_target_day_forecast")
def test_weather_scan_rejects_full_v2_rule_with_wrong_resolution_station(mock_forecast):
    listed = market("KXHIGHNY-26JUL11-T90", floor=90)
    client = _client({"KXHIGHNY": [listed]})
    client.get_market.side_effect = None
    client.get_market.return_value = dict(
        listed,
        rules_primary=(
            "Resolution source: Daily Climate Report issued by the National Weather "
            "Service for LaGuardia Airport, New York."
        ),
    )

    assert scanner.scan_weather(client, MagicMock(), NOW) == []
    mock_forecast.assert_not_called()


@patch("kalshi_bot.scanner.get_target_day_forecast")
def test_weather_candidate_gets_model_prob_and_edges(mock_forecast):
    mock_forecast.return_value = MagicMock(high_fahrenheit=85, issued_at=NOW)
    series_map = {"KXHIGHNY": [market("KXHIGHNY-26JUL11-B8485", yes_ask=30, no_ask=72,
                                      floor=84, cap=85)]}
    out = scanner.scan_weather(_client(series_map), MagicMock(), NOW)
    assert len(out) == 1
    c = out[0]
    assert c.station == "KNYC"
    assert 0 < c.model_prob < 1
    assert c.forecast_high == 85
    # bracket centered on forecast: prob ~0.25; buying yes at 30 has edge ~ -6
    assert isinstance(c.edge_yes_cents, int)
    assert isinstance(c.edge_no_cents, int)


@patch("kalshi_bot.scanner.get_target_day_forecast")
def test_markets_without_prices_skipped(mock_forecast):
    m = market("KXHIGHNY-26JUL11-T90", floor=90)
    m["yes_ask"] = None
    out = scanner.scan_weather(_client({"KXHIGHNY": [m]}), MagicMock(), NOW)
    assert out == []
    mock_forecast.assert_not_called()


@patch("kalshi_bot.scanner.get_target_day_forecast", side_effect=RuntimeError("NWS down"))
def test_weather_failure_does_not_kill_scan(mock_forecast):
    series_map = {"KXHIGHNY": [market("KXHIGHNY-26JUL11-T90", floor=90)]}
    assert scanner.scan_weather(_client(series_map), MagicMock(), NOW) == []


@patch("kalshi_bot.scanner.get_target_day_forecast")
def test_stale_forecast_is_not_a_candidate(mock_forecast):
    mock_forecast.return_value = MagicMock(
        high_fahrenheit=85,
        issued_at=datetime(2026, 7, 10, 13, 59, tzinfo=timezone.utc),
    )

    out = scanner.scan_weather(
        _client({"KXHIGHNY": [market("KXHIGHNY-26JUL11-T90", floor=90)]}),
        MagicMock(),
        NOW,
    )

    assert out == []


@patch("kalshi_bot.scanner.get_target_day_forecast")
def test_close_at_twelve_hours_is_not_a_candidate(mock_forecast):
    candidate = market("KXHIGHNY-26JUL11-T90", floor=90)
    candidate["close_time"] = "2026-07-11T08:00:00Z"

    out = scanner.scan_weather(_client({"KXHIGHNY": [candidate]}), MagicMock(), NOW)

    assert out == []
    mock_forecast.assert_not_called()


@patch("kalshi_bot.scanner.get_target_day_forecast", side_effect=ValueError("no target date"))
def test_unavailable_target_date_is_not_a_candidate(mock_forecast):
    out = scanner.scan_weather(
        _client({"KXHIGHNY": [market("KXHIGHNY-26JUL11-T90", floor=90)]}),
        MagicMock(),
        NOW,
    )

    assert out == []


@patch("kalshi_bot.scanner.scan_weather", return_value=[])
def test_legacy_scan_never_reclassifies_weather_series_as_watches(mock_weather_scan):
    denver = market("KXHIGHDEN-26JUL11-T88", floor=88)
    malformed = market("KXHIGHBOGUS-26JUL11-T88", floor=88)
    client = _client({"KXHIGHDEN": [denver], "KXHIGHBOGUS": [malformed]})

    assert scanner.scan(client, ["KXHIGHDEN", "KXHIGHBOGUS"]) == []
    assert client.get_markets.call_count == 0
    mock_weather_scan.assert_called_once()
