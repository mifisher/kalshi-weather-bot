from datetime import date

import pytest

from kalshi_bot.weather import ResolvedWeatherMarket


MIDWAY_RULE = (
    "The highest temperature recorded at Chicago Midway, Illinois according to "
    "the National Weather Service's Climatological Report (Daily)."
)
MIDWAY_LIVE_STYLE_RULE = (
    "Resolution source: The market resolves to the maximum temperature reported "
    "in the National Weather Service Daily Climate Report for Chicago Midway, Illinois."
)
DENVER_RULE_WITHOUT_STATION = {
    "ticker": "KXHIGHDEN-26JUL11-T88",
    "rules_primary": "The final value is the high temperature in Denver.",
    "cap_strike": 88,
    "close_time": "2026-07-12T05:59:00Z",
}


def test_chicago_rule_requires_midway_mapping():
    market = {
        "ticker": "KXHIGHCHI-26JUL11-T88",
        "rules_primary": MIDWAY_RULE,
        "cap_strike": 88,
        "close_time": "2026-07-12T05:59:00Z",
    }

    resolved = ResolvedWeatherMarket.from_market(market)

    assert resolved.station == "KMDW"
    assert resolved.target_date == date(2026, 7, 11)


def test_chicago_rule_accepts_live_style_nws_daily_climate_wording():
    resolved = ResolvedWeatherMarket.from_market({
        "ticker": "KXHIGHCHI-26JUL11-T88",
        "rules_primary": MIDWAY_LIVE_STYLE_RULE,
    })

    assert resolved.station == "KMDW"


@pytest.mark.parametrize(("ticker", "rule_text", "station"), [
    (
        "KXHIGHNY-26JUL16-T96",
        "If the highest temperature recorded in Central Park, New York for July 16, "
        "2026 as reported by the National Weather Service's Climatological Report "
        "(Daily), is greater than 96°, then the market resolves to Yes.",
        "KNYC",
    ),
    (
        "KXHIGHCHI-26JUL16-T99",
        "If the highest temperature recorded at Chicago Midway, IL for July 16, "
        "2026, is greater than 99° according to the National Weather Service's "
        "Climatological Report (Daily), then the market resolves to Yes.",
        "KMDW",
    ),
    (
        "KXHIGHMIA-26JUL16-T97",
        "If the highest temperature recorded at Miami International Airport for July "
        "16, 2026 as reported by the National Weather Service's Climatological Report "
        "(Daily), is greater than 97°, then the market resolves to Yes.",
        "KMIA",
    ),
    (
        "KXHIGHAUS-26JUL16-T91",
        "If the highest temperature recorded in Austin Bergstrom for July 16, 2026 "
        "as reported by the National Weather Service's Climatological Report (Daily), "
        "is greater than 91°, then the market resolves to Yes.",
        "KAUS",
    ),
])
def test_current_kalshi_weather_rules_bind_each_series_to_its_nws_station(
    ticker, rule_text, station
):
    resolved = ResolvedWeatherMarket.from_market({
        "ticker": ticker,
        "rules_primary": rule_text,
    })

    assert resolved.station == station


def test_unknown_denver_source_is_untradeable():
    with pytest.raises(ValueError, match="unverified resolution station"):
        ResolvedWeatherMarket.from_market(DENVER_RULE_WITHOUT_STATION)


def test_chicago_rule_rejects_midway_mention_when_ohare_is_resolution_source():
    market = {
        "ticker": "KXHIGHCHI-26JUL11-T88",
        "rules_primary": (
            "Chicago Midway is one of several area stations. The highest temperature "
            "recorded at Chicago O'Hare, Illinois according to the National Weather "
            "Service's Climatological Report (Daily) determines this market."
        ),
    }

    with pytest.raises(ValueError, match="unverified resolution station"):
        ResolvedWeatherMarket.from_market(market)


def test_chicago_rule_rejects_midway_nws_report_mentioned_only_as_information():
    market = {
        "ticker": "KXHIGHCHI-26JUL11-T88",
        "rules_primary": (
            "This market resolves to the highest temperature recorded at Chicago "
            "O'Hare, Illinois according to the National Weather Service's "
            "Climatological Report (Daily). The National Weather Service Daily "
            "Climate Report for Chicago Midway, Illinois is informational only."
        ),
    }

    with pytest.raises(ValueError, match="unverified resolution station"):
        ResolvedWeatherMarket.from_market(market)


def test_chicago_rule_rejects_midway_reference_after_ohare_resolution_clause():
    market = {
        "ticker": "KXHIGHCHI-26JUL11-T88",
        "rules_primary": (
            "This market resolves to the highest temperature recorded at Chicago "
            "O'Hare, Illinois according to the National Weather Service's "
            "Climatological Report (Daily); see the National Weather Service Daily "
            "Climate Report for Chicago Midway, Illinois for local context."
        ),
    }

    with pytest.raises(ValueError, match="unverified resolution station"):
        ResolvedWeatherMarket.from_market(market)


def test_chicago_rule_rejects_another_sentence_with_ohare_resolution_binding():
    market = {
        "ticker": "KXHIGHCHI-26JUL11-T88",
        "rules_primary": (
            "The highest temperature recorded at Chicago O'Hare, Illinois according to "
            "the National Weather Service's Climatological Report (Daily) determines "
            "this market. The market resolves to the maximum temperature reported in "
            "the National Weather Service Daily Climate Report for Chicago Midway, Illinois."
        ),
    }

    with pytest.raises(ValueError, match="unverified resolution station"):
        ResolvedWeatherMarket.from_market(market)


def test_chicago_rule_rejects_midway_when_daily_source_is_not_nws():
    market = {
        "ticker": "KXHIGHCHI-26JUL11-T88",
        "rules_primary": (
            "The highest temperature recorded at Chicago Midway, Illinois according to "
            "AccuWeather determines this market. The National Weather Service's "
            "Climatological Report (Daily) for Chicago O'Hare is informational only."
        ),
    }

    with pytest.raises(ValueError, match="unverified resolution station"):
        ResolvedWeatherMarket.from_market(market)
