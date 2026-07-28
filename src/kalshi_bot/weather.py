"""Rule-aligned NWS forecasts for Kalshi daily-high contracts."""

import math
import os
import re
from dataclasses import dataclass
from datetime import date, datetime
from typing import Any, Mapping
from zoneinfo import ZoneInfo

import requests

# api.weather.gov asks callers to identify themselves with contact info.
# Set NWS_CONTACT to your own email or project URL before running.
NWS_CONTACT = os.environ.get("NWS_CONTACT", "https://github.com/mifisher/kalshi-weather-bot")
NWS_HEADERS = {"User-Agent": f"kalshi-weather-bot ({NWS_CONTACT})"}

# NWS CLI products are indexed by their issuing climate location, not by the
# ASOS station code used in the Kalshi rule.  These are deliberately explicit:
# an unknown station must stay unresolved rather than guessing a nearby site.
CLIMATE_PRODUCT_LOCATIONS = {
    "KNYC": "NYC",
    "KMDW": "MDW",
    "KMIA": "MIA",
    "KAUS": "AUS",
}


@dataclass(frozen=True)
class StationRule:
    resolution_phrase: str
    station: str
    latitude: float
    longitude: float
    timezone: str
    source_names: tuple[str, ...]


WEATHER_RULES = {
    "KXHIGHNY": StationRule(
        "Central Park, New York", "KNYC", 40.7831, -73.9712, "America/New_York",
        ("Central Park",),
    ),
    "KXHIGHCHI": StationRule(
        "Chicago Midway", "KMDW", 41.78598, -87.75242, "America/Chicago",
        ("Chicago Midway",),
    ),
    "KXHIGHMIA": StationRule(
        "Miami International Airport", "KMIA", 25.7959, -80.2870, "America/New_York",
        # Kalshi's contract rule text says "Miami International Airport", but
        # the Miami/South Florida NWS office's own CLI product never does —
        # it identifies itself only as "MIAMI,FL" / "THE MIAMI CLIMATE
        # SUMMARY". "Miami" is a strict superset match: it still accepts the
        # Kalshi rule wording while also accepting the NWS report wording.
        ("Miami International Airport", "Miami International", "Miami"),
    ),
    "KXHIGHAUS": StationRule(
        "Austin Bergstrom", "KAUS", 30.1975, -97.6664, "America/Chicago",
        ("Austin Bergstrom", "Austin-Bergstrom"),
    ),
}

_EVENT_TICKER = re.compile(r"^(KXHIGH[A-Z]+)-(\d{2}[A-Z]{3}\d{2})(?:-|$)")


_NWS_DAILY_REPORT = re.compile(
    r"\b(?:daily\s+(?:climate|climatological)\s+report|"
    r"climatological\s+report\s*\(\s*daily\s*\))(?=\W|$)",
    re.IGNORECASE,
)
_NWS_NAME = re.compile(r"\bNational\s+Weather\s+Service\b", re.IGNORECASE)
_RESOLUTION_VERB = re.compile(r"\b(?:this\s+)?(?:market|contract)\s+resolves?\b", re.IGNORECASE)
_RECORDED_TEMPERATURE_LOCATION = re.compile(
    r"\b(?:highest|maximum)\s+temperature\s+recorded\s+(?:at|in)\s+"
    r"(?P<location>.+?)\s+\b(?:according\s+to|as\s+reported\s+by)\b",
    re.IGNORECASE,
)


def _source_mentions_station(text: str, rule: StationRule) -> bool:
    """Accept ordinary punctuation changes without accepting another station."""
    for source_name in rule.source_names:
        flexible_name = re.escape(source_name).replace(r"\ ", r"[\s-]+")
        if re.search(rf"\b{flexible_name}\b", text, re.IGNORECASE):
            return True
    return False


def _station_name_pattern(rule: StationRule) -> str:
    return "(?:" + "|".join(
        re.escape(source_name).replace(r"\ ", r"[\s-]+")
        for source_name in rule.source_names
    ) + ")"


def _is_nws_daily_resolution_clause(clause: str) -> bool:
    return (
        _NWS_NAME.search(clause) is not None
        and _NWS_DAILY_REPORT.search(clause) is not None
        and (
            _RESOLUTION_VERB.search(clause) is not None
            or _RECORDED_TEMPERATURE_LOCATION.search(clause) is not None
        )
    )


def _has_expected_station_binding(clause: str, rule: StationRule) -> bool:
    if _is_nws_daily_resolution_clause(clause):
        for match in _RECORDED_TEMPERATURE_LOCATION.finditer(clause):
            if _source_mentions_station(match.group("location"), rule):
                return True

    station = _station_name_pattern(rule)
    recorded_station_source = re.search(
        rf"\b(?:highest|maximum)\s+temperature\s+recorded\s+at\s+{station}\b"
        rf".*?\baccording\s+to\b.*?\bNational\s+Weather\s+Service\b"
        rf".*?{_NWS_DAILY_REPORT.pattern}",
        clause,
        re.IGNORECASE,
    )
    if recorded_station_source is not None:
        return True

    return re.search(
        rf"\b(?:this\s+)?(?:market|contract)\s+resolves?\b.*?"
        rf"{_NWS_DAILY_REPORT.pattern}.*?\b(?:for|at)\s+{station}\b",
        clause,
        re.IGNORECASE,
    ) is not None


def _has_conflicting_resolution_binding(clause: str, rule: StationRule) -> bool:
    """Return true when this resolution clause names another station.

    A later nearby reference to the expected station cannot repair an earlier
    resolution source.  This deliberately treats an ambiguous resolver as
    untradeable rather than inferring which of two stations is authoritative.
    """
    if not _is_nws_daily_resolution_clause(clause):
        return False

    for match in _RECORDED_TEMPERATURE_LOCATION.finditer(clause):
        if not _source_mentions_station(match.group("location"), rule):
            return True

    report_station = re.search(
        rf"\b(?:this\s+)?(?:market|contract)\s+resolves?\b.*?"
        rf"{_NWS_DAILY_REPORT.pattern}.*?\b(?:for|at)\s+"
        r"(?P<location>[^,;.\n]+)",
        clause,
        re.IGNORECASE,
    )
    if report_station is not None and not _source_mentions_station(
        report_station.group("location"), rule
    ):
        return True

    return not _has_expected_station_binding(clause, rule)


def _has_canonical_resolution_source(text: str, rule: StationRule) -> bool:
    """Require an unambiguous NWS daily resolution clause for the named station."""
    clauses = [
        clause.strip()
        for statement in re.split(r"[.\n]+", text)
        for clause in statement.split(";")
        if clause.strip()
    ]
    if any(_has_conflicting_resolution_binding(clause, rule) for clause in clauses):
        return False
    return any(_has_expected_station_binding(clause, rule) for clause in clauses)


@dataclass(frozen=True)
class ResolvedWeatherMarket:
    ticker: str
    series: str
    target_date: date
    station: str
    latitude: float
    longitude: float
    timezone: str

    @classmethod
    def from_market(cls, raw: Mapping[str, Any]) -> "ResolvedWeatherMarket":
        event_ticker = str(raw.get("event_ticker") or raw.get("ticker") or "")
        match = _EVENT_TICKER.match(event_ticker)
        if not match:
            raise ValueError("malformed weather event ticker")

        series, encoded_date = match.groups()
        rule = WEATHER_RULES.get(series)
        if rule is None:
            raise ValueError("unverified resolution station")

        rules_primary = raw.get("rules_primary")
        if not isinstance(rules_primary, str) or not _has_canonical_resolution_source(rules_primary, rule):
            raise ValueError("unverified resolution station")

        try:
            target_date = datetime.strptime(encoded_date, "%y%b%d").date()
        except ValueError as exc:
            raise ValueError("malformed weather event date") from exc

        return cls(
            ticker=str(raw.get("ticker") or event_ticker),
            series=series,
            target_date=target_date,
            station=rule.station,
            latitude=rule.latitude,
            longitude=rule.longitude,
            timezone=rule.timezone,
        )


@dataclass(frozen=True)
class ForecastSnapshot:
    station: str
    target_date: date
    high_fahrenheit: int
    issued_at: datetime
    point_url: str
    hourly_url: str


def _parse_timestamp(value: Any, field: str) -> datetime:
    if not isinstance(value, str):
        raise ValueError(f"missing {field}")
    parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if parsed.tzinfo is None:
        raise ValueError(f"{field} must include a timezone")
    return parsed


def _forecast_freshness_timestamp(properties: Mapping[str, Any]) -> datetime:
    """Read the NWS forecast update timestamp across supported payload shapes.

    NWS's current GeoJSON hourly feed exposes ``updateTime`` and ``generatedAt``;
    older payloads exposed ``updated``.  Prefer the forecast update time, then
    retain the legacy field, and use generation time only when neither is
    available.  Each is source-provided ISO-8601 data rather than local receipt
    time, so a stale cached response cannot be made to look fresh.
    """
    for field in ("updateTime", "updated", "generatedAt"):
        value = properties.get(field)
        if isinstance(value, str):
            return _parse_timestamp(value, f"NWS forecast {field}")
    raise ValueError("missing NWS forecast issue time")


def get_target_day_forecast(
    resolved: ResolvedWeatherMarket, session: requests.Session | None = None
) -> ForecastSnapshot:
    """Fetch the highest hourly forecast for this contract's local day."""
    session = session or requests.Session()
    point_url = f"https://api.weather.gov/points/{resolved.latitude},{resolved.longitude}"
    point = session.get(point_url, headers=NWS_HEADERS, timeout=30)
    point.raise_for_status()
    hourly_url = point.json().get("properties", {}).get("forecastHourly")
    if not isinstance(hourly_url, str):
        raise ValueError("missing NWS hourly forecast URL")

    hourly = session.get(hourly_url, headers=NWS_HEADERS, timeout=30)
    hourly.raise_for_status()
    properties = hourly.json().get("properties", {})
    issued_at = _forecast_freshness_timestamp(properties)
    local_zone = ZoneInfo(resolved.timezone)
    target_temperatures = []
    for period in properties.get("periods", []):
        try:
            start = _parse_timestamp(period.get("startTime"), "NWS hourly start time")
            temperature = int(period["temperature"])
        except (KeyError, TypeError, ValueError):
            continue
        if start.astimezone(local_zone).date() == resolved.target_date:
            target_temperatures.append(temperature)

    if not target_temperatures:
        raise ValueError("NWS hourly forecast has no periods for contract date")
    return ForecastSnapshot(
        station=resolved.station,
        target_date=resolved.target_date,
        high_fahrenheit=max(target_temperatures),
        issued_at=issued_at,
        point_url=point_url,
        hourly_url=hourly_url,
    )


def _daily_climate_high_from_text(
    text: str, rule: StationRule, target_date: date
) -> int | None:
    """Extract one unambiguous observed maximum from a canonical CLI product."""
    if (
        "CLIMATE REPORT" not in text.upper()
        or not _NWS_NAME.search(text)
        or not _source_mentions_station(text, rule)
    ):
        return None
    summary_date = re.search(
        r"CLIMATE\s+SUMMARY\s+FOR\s+([A-Z]+)\s+(\d{1,2})\s+(\d{4})",
        text,
        re.IGNORECASE,
    )
    if summary_date is None:
        return None
    try:
        observed_date = datetime.strptime(
            " ".join(summary_date.groups()), "%B %d %Y"
        ).date()
    except ValueError:
        return None
    if observed_date != target_date:
        return None
    highs = {
        int(value)
        for value in re.findall(r"\bMAXIMUM\s+(-?\d{1,3})\b", text, re.IGNORECASE)
    }
    if len(highs) != 1:
        return None
    high = highs.pop()
    return high if -100 <= high <= 150 else None


def resolve_daily_climate_high(
    station: str, target_date: date, session: requests.Session | None = None
) -> int | None:
    """Read the NWS Daily Climate Report and return only a unique exact high.

    Product text varies by issuing office, so a missing date, station, or
    maximum is intentionally not guessed.  This helper never performs an
    exchange operation and converts unavailable/ambiguous reports to None.
    """
    location = CLIMATE_PRODUCT_LOCATIONS.get(station)
    rule = next((item for item in WEATHER_RULES.values() if item.station == station), None)
    if location is None or rule is None:
        return None
    session = session or requests.Session()
    listing_url = f"https://api.weather.gov/products/types/CLI/locations/{location}"
    try:
        listing = session.get(listing_url, headers=NWS_HEADERS, timeout=30)
        listing.raise_for_status()
        products = listing.json().get("@graph", [])
        if not isinstance(products, list):
            return None
        highs: set[int] = set()
        for product in products:
            if not isinstance(product, Mapping):
                continue
            product_url = product.get("@id") or product.get("id")
            if not isinstance(product_url, str):
                continue
            response = session.get(product_url, headers=NWS_HEADERS, timeout=30)
            response.raise_for_status()
            text = response.json().get("productText")
            if not isinstance(text, str):
                continue
            high = _daily_climate_high_from_text(text, rule, target_date)
            if high is not None:
                highs.add(high)
    except (requests.RequestException, TypeError, ValueError):
        return None
    return highs.pop() if len(highs) == 1 else None


def resolve_pending_weather_observations(journal, now: datetime, session: requests.Session) -> int:
    """Resolve only expired samples with one unambiguous NWS CLI maximum."""
    resolved_count = 0
    for observation in journal.unresolved_weather_observations_before(now):
        high = resolve_daily_climate_high(observation.station, observation.target_date, session)
        if high is not None:
            resolved_count += int(journal.resolve_weather_observation(observation, high))
    return resolved_count


def _cdf(x: float, mu: float, sigma: float) -> float:
    return 0.5 * (1 + math.erf((x - mu) / (sigma * math.sqrt(2))))


def prob_above(forecast: float, threshold: float, sigma: float = 3.0) -> float:
    """P(high > threshold) with an integer-temperature continuity correction."""
    return 1 - _cdf(threshold - 0.5, forecast, sigma)


def prob_between(forecast: float, lo: float, hi: float, sigma: float = 3.0) -> float:
    """P(lo <= high <= hi) for integer-degree bracket markets."""
    return _cdf(hi + 0.5, forecast, sigma) - _cdf(lo - 0.5, forecast, sigma)
