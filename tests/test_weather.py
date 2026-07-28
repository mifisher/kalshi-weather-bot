from datetime import date
from unittest.mock import MagicMock

import pytest

from kalshi_bot.weather import (
    CLIMATE_PRODUCT_LOCATIONS,
    ResolvedWeatherMarket,
    get_target_day_forecast,
    prob_above,
    prob_between,
    resolve_daily_climate_high,
)


MIDWAY_RULE = (
    "The highest temperature recorded at Chicago Midway, Illinois according to "
    "the National Weather Service's Climatological Report (Daily)."
)


def test_prob_above_at_forecast_near_half():
    # threshold == forecast: with the -0.5 continuity shift this is > 0.5
    p = prob_above(85.0, 85.0)
    assert 0.5 < p < 0.65


def test_prob_above_monotonic_in_threshold():
    assert prob_above(85, 80) > prob_above(85, 85) > prob_above(85, 90)


def test_prob_above_far_tails():
    assert prob_above(85, 60) > 0.999
    assert prob_above(85, 110) < 0.001


def test_prob_between_plus_tails_is_one():
    f = 85.0
    total = (1 - prob_above(f, 80)) + prob_between(f, 80, 89) + prob_above(f, 90)
    assert total == pytest.approx(1.0, abs=1e-9)


def test_prob_between_centered_is_largest():
    assert prob_between(85, 84, 86) > prob_between(85, 88, 90)


def _resp(payload):
    r = MagicMock()
    r.json.return_value = payload
    r.raise_for_status.return_value = None
    return r


def test_hourly_forecast_selects_contract_local_date_not_today_response():
    session = MagicMock()
    session.get.side_effect = [
        _resp({"properties": {
            "forecastHourly": "https://api.weather.gov/gridpoints/OKX/33,37/forecast/hourly",
        }}),
        _resp({"properties": {
            "updated": "2026-07-10T18:00:00+00:00",
            "periods": [
                {"startTime": "2026-07-10T14:00:00-04:00", "temperature": 99},
                {"startTime": "2026-07-11T02:00:00-04:00", "temperature": 77},
                {"startTime": "2026-07-11T15:00:00-04:00", "temperature": 88},
                {"startTime": "2026-07-12T02:00:00-04:00", "temperature": 91},
            ],
        }}),
    ]
    resolved = ResolvedWeatherMarket.from_market({
        "ticker": "KXHIGHNY-26JUL11-T88",
        "rules_primary": (
            "The highest temperature recorded at Central Park, New York according to "
            "the National Weather Service's Climatological Report (Daily)."
        ),
    })

    snapshot = get_target_day_forecast(resolved, session)

    assert snapshot.target_date == date(2026, 7, 11)
    assert snapshot.high_fahrenheit == 88
    assert snapshot.issued_at.isoformat() == "2026-07-10T18:00:00+00:00"
    first_url = session.get.call_args_list[0].args[0]
    assert first_url == "https://api.weather.gov/points/40.7831,-73.9712"


def test_hourly_forecast_uses_nws_update_time_when_legacy_updated_is_absent():
    session = MagicMock()
    session.get.side_effect = [
        _resp({"properties": {
            "forecastHourly": "https://api.weather.gov/gridpoints/LOT/75,73/forecast/hourly",
        }}),
        _resp({"properties": {
            "updateTime": "2026-07-16T02:01:21+00:00",
            "generatedAt": "2026-07-16T03:09:23+00:00",
            "periods": [
                {"startTime": "2026-07-16T14:00:00-05:00", "temperature": 99},
            ],
        }}),
    ]
    resolved = ResolvedWeatherMarket.from_market({
        "ticker": "KXHIGHCHI-26JUL16-T99",
        "rules_primary": MIDWAY_RULE,
    })

    snapshot = get_target_day_forecast(resolved, session)

    assert snapshot.issued_at.isoformat() == "2026-07-16T02:01:21+00:00"


def test_hourly_forecast_uses_nws_generated_at_only_when_update_time_is_absent():
    session = MagicMock()
    session.get.side_effect = [
        _resp({"properties": {
            "forecastHourly": "https://api.weather.gov/gridpoints/LOT/75,73/forecast/hourly",
        }}),
        _resp({"properties": {
            "generatedAt": "2026-07-16T03:09:23+00:00",
            "periods": [
                {"startTime": "2026-07-16T14:00:00-05:00", "temperature": 99},
            ],
        }}),
    ]
    resolved = ResolvedWeatherMarket.from_market({
        "ticker": "KXHIGHCHI-26JUL16-T99",
        "rules_primary": MIDWAY_RULE,
    })

    snapshot = get_target_day_forecast(resolved, session)

    assert snapshot.issued_at.isoformat() == "2026-07-16T03:09:23+00:00"


def test_daily_climate_resolver_accepts_one_station_and_date_matched_nws_report():
    session = MagicMock()
    session.get.side_effect = [
        _resp({"@graph": [{"@id": "https://api.weather.gov/products/one"}]}),
        _resp({"productText": """
            CLIMDW
            CLIMATE REPORT
            NATIONAL WEATHER SERVICE CHICAGO IL
            THE CHICAGO MIDWAY CLIMATE SUMMARY FOR JULY 12 2026
            TEMPERATURE (F)
            MAXIMUM  83  2:00 PM
        """}),
    ]

    high = resolve_daily_climate_high("KMDW", date(2026, 7, 12), session)

    assert high == 83
    assert "products/types/CLI/locations/MDW" in session.get.call_args_list[0].args[0]


def test_daily_climate_resolver_accepts_miami_office_report_naming_convention():
    # Regression test: the Miami/South Florida NWS office identifies itself
    # as "NATIONAL WEATHER SERVICE MIAMI,FL" / "THE MIAMI CLIMATE SUMMARY" —
    # it never writes "Miami International Airport" or "Miami International"
    # anywhere in the actual CLI product, unlike the Kalshi contract rule
    # text. Fixture text below is trimmed verbatim from a real NWS CLIMIA
    # product (fetched 2026-07-28) that the resolver was silently rejecting.
    session = MagicMock()
    session.get.side_effect = [
        _resp({"@graph": [{"@id": "https://api.weather.gov/products/one"}]}),
        _resp({"productText": """
            CLIMIA
            CLIMATE REPORT
            NATIONAL WEATHER SERVICE MIAMI,FL
            ...THE MIAMI CLIMATE SUMMARY FOR JULY 27 2026...
            TEMPERATURE (F)
             YESTERDAY
              MAXIMUM         92   1:18 PM
        """}),
    ]

    high = resolve_daily_climate_high("KMIA", date(2026, 7, 27), session)

    assert high == 92


def test_daily_climate_locations_target_each_station_specific_nws_cli_feed():
    assert CLIMATE_PRODUCT_LOCATIONS == {
        "KNYC": "NYC",
        "KMDW": "MDW",
        "KMIA": "MIA",
        "KAUS": "AUS",
    }


def test_daily_climate_resolver_leaves_ambiguous_reports_unresolved():
    session = MagicMock()
    session.get.side_effect = [
        _resp({"@graph": [
            {"@id": "https://api.weather.gov/products/one"},
            {"@id": "https://api.weather.gov/products/two"},
        ]}),
        _resp({"productText": """
            CLIMATE REPORT NATIONAL WEATHER SERVICE CHICAGO IL
            THE CHICAGO MIDWAY CLIMATE SUMMARY FOR JULY 12 2026
            MAXIMUM 83
        """}),
        _resp({"productText": """
            CLIMATE REPORT NATIONAL WEATHER SERVICE CHICAGO IL
            THE CHICAGO MIDWAY CLIMATE SUMMARY FOR JULY 12 2026
            MAXIMUM 84
        """}),
    ]

    assert resolve_daily_climate_high("KMDW", date(2026, 7, 12), session) is None
