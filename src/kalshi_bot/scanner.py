"""Rule-aligned weather candidate selection."""

import logging
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from typing import Any, Mapping

import requests

from .fees import expected_edge_cents
from .kalshi_client import KalshiClient
from .weather import (
    WEATHER_RULES,
    ForecastSnapshot,
    ResolvedWeatherMarket,
    get_target_day_forecast,
    prob_above,
    prob_between,
)

log = logging.getLogger(__name__)

WATCH_LIMIT = 15
WEATHER_MIN_HOURS_TO_CLOSE = 12
WEATHER_MAX_FORECAST_AGE = timedelta(hours=6)


@dataclass(frozen=True)
class WeatherCandidate:
    ticker: str
    title: str
    station: str
    target_date: date
    forecast: ForecastSnapshot
    forecast_high: int
    yes_bid: int
    yes_ask: int
    no_bid: int
    no_ask: int
    volume: float
    close_time: str
    floor_strike: int | None
    cap_strike: int | None
    model_prob: float
    edge_yes_cents: int
    edge_no_cents: int


def _too_close_to_expiry(close_time: str | None, now: datetime) -> bool:
    if not close_time:
        return True
    try:
        close = datetime.fromisoformat(close_time.replace("Z", "+00:00"))
    except ValueError:
        return True
    if close.tzinfo is None:
        return True
    return close <= now.astimezone(timezone.utc) + timedelta(hours=WEATHER_MIN_HOURS_TO_CLOSE)


def _market_prob(market: Mapping[str, Any], forecast: float) -> float | None:
    """Model probability that the market resolves YES from its strike fields."""
    floor = market.get("floor_strike")
    cap = market.get("cap_strike")
    if floor is not None and cap is not None:
        return prob_between(forecast, floor, cap)
    if floor is not None:
        return prob_above(forecast, floor + 1)
    if cap is not None:
        return 1 - prob_above(forecast, cap)
    return None


def _price_cents(market: Mapping[str, Any], field: str) -> int | None:
    value = market.get(field)
    if value is not None:
        return int(value)
    dollars = market.get(f"{field}_dollars")
    if dollars is not None:
        return round(float(dollars) * 100)
    return None


def _volume(market: Mapping[str, Any]) -> float:
    if market.get("volume") is not None:
        return float(market["volume"])
    if market.get("volume_fp") is not None:
        return float(market["volume_fp"])
    return 0.0


def _base_candidate(market: Mapping[str, Any], kind: str) -> dict[str, Any]:
    """Legacy watch-list representation retained until its replacement task."""
    return {
        "ticker": market["ticker"],
        "title": market.get("title", ""),
        "yes_bid": _price_cents(market, "yes_bid"),
        "yes_ask": _price_cents(market, "yes_ask"),
        "no_bid": _price_cents(market, "no_bid"),
        "no_ask": _price_cents(market, "no_ask"),
        "volume": _volume(market),
        "close_time": market.get("close_time"),
        "kind": kind,
        "model_prob": None,
        "edge_yes_cents": None,
        "edge_no_cents": None,
        "floor_strike": market.get("floor_strike"),
        "cap_strike": market.get("cap_strike"),
    }


def _forecast_is_stale(snapshot: ForecastSnapshot, now: datetime) -> bool:
    issued_at = snapshot.issued_at
    if issued_at.tzinfo is None:
        return True
    return now.astimezone(timezone.utc) - issued_at.astimezone(timezone.utc) > WEATHER_MAX_FORECAST_AGE


def scan_weather(
    client: KalshiClient, session: requests.Session | None, now: datetime
) -> list[WeatherCandidate]:
    """Return only candidates whose rule, local date, prices, and forecast are valid."""
    candidates: list[WeatherCandidate] = []
    for series in WEATHER_RULES:
        try:
            markets = client.get_markets(series_ticker=series, status="open")
        except Exception:
            log.exception("weather market scan failed for %s", series)
            continue
        for market in markets:
            try:
                listed_ticker = str(market.get("ticker") or "")
                if not listed_ticker:
                    continue
                # The list endpoint is a discovery feed only.  Settlement text
                # is authoritative only on the full V2 market record.
                full_market = client.get_market(listed_ticker)
                if str(full_market.get("ticker") or "") != listed_ticker:
                    raise ValueError("authoritative market ticker mismatch")
                resolved = ResolvedWeatherMarket.from_market(full_market)
                if resolved.series != series:
                    continue
                yes_bid = _price_cents(full_market, "yes_bid")
                yes_ask = _price_cents(full_market, "yes_ask")
                no_bid = _price_cents(full_market, "no_bid")
                no_ask = _price_cents(full_market, "no_ask")
                if None in (yes_bid, yes_ask, no_bid, no_ask):
                    continue
                close_time = full_market.get("close_time")
                if not isinstance(close_time, str) or _too_close_to_expiry(close_time, now):
                    continue
                snapshot = get_target_day_forecast(resolved, session)
                if _forecast_is_stale(snapshot, now):
                    continue
                probability = _market_prob(full_market, snapshot.high_fahrenheit)
                if probability is None:
                    continue
            except Exception:
                log.exception("weather market skipped: %s", market.get("ticker", "unknown"))
                continue

            candidates.append(WeatherCandidate(
                ticker=resolved.ticker,
                title=str(full_market.get("title", "")),
                station=resolved.station,
                target_date=resolved.target_date,
                forecast=snapshot,
                forecast_high=snapshot.high_fahrenheit,
                yes_bid=yes_bid,
                yes_ask=yes_ask,
                no_bid=no_bid,
                no_ask=no_ask,
                volume=_volume(full_market),
                close_time=close_time,
                floor_strike=full_market.get("floor_strike"),
                cap_strike=full_market.get("cap_strike"),
                model_prob=round(probability, 4),
                edge_yes_cents=expected_edge_cents(probability, yes_ask, 1),
                edge_no_cents=expected_edge_cents(1 - probability, no_ask, 1),
            ))
    return candidates


def scan(
    client: KalshiClient,
    watch_series: list[str],
    session: requests.Session | None = None,
) -> list[dict[str, Any]]:
    """Compatibility adapter for the legacy run loop pending its rebuild."""
    now = datetime.now(timezone.utc)
    weather = [
        {
            "ticker": candidate.ticker,
            "title": candidate.title,
            "yes_bid": candidate.yes_bid,
            "yes_ask": candidate.yes_ask,
            "no_bid": candidate.no_bid,
            "no_ask": candidate.no_ask,
            "volume": candidate.volume,
            "close_time": candidate.close_time,
            "kind": "weather",
            "model_prob": candidate.model_prob,
            "edge_yes_cents": candidate.edge_yes_cents,
            "edge_no_cents": candidate.edge_no_cents,
            "floor_strike": candidate.floor_strike,
            "cap_strike": candidate.cap_strike,
            "forecast_high": candidate.forecast_high,
        }
        for candidate in scan_weather(client, session, now)
    ]
    watch: list[dict[str, Any]] = []
    for series in watch_series:
        if series.startswith("KXHIGH"):
            continue
        try:
            markets = client.get_markets(series_ticker=series, status="open")
        except Exception:
            log.exception("watch scan failed for %s", series)
            continue
        for market in markets:
            candidate = _base_candidate(market, "watch")
            if candidate["yes_ask"] is not None and candidate["no_ask"] is not None:
                watch.append(candidate)
    watch.sort(key=lambda candidate: candidate["volume"], reverse=True)
    return weather + watch[:WATCH_LIMIT]
