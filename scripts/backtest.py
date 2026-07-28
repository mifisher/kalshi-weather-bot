"""Backtest the weather model against years of historical forecasts/outcomes.

Purpose: the live collector needs ~100 resolved observations per
(station, lead-time) cell before that cell can trade, which at observed
rates lands in September 2026 for the fastest cell. This script answers
the same question the live gate asks — is the model calibrated, and does
it beat climatology? — using historical data available today.

It deliberately imports and calls the bot's own scoring functions
(probability_from_empirical_errors / expected_calibration_error /
brier_score / climatology_brier_score / split_by_issue_time). A
reimplementation would validate the backtest, not the bot.

Data sources
------------
Observed daily highs : IEM daily.py (ASOS computed daily summaries)
Historical forecasts : IEM mos.py (NBS = National Blend of Models, the
                       guidance the official NWS forecast is built from)

Known substitution: live, the bot reads the NWS hourly *gridpoint*
forecast (human-edited). Here we use NBS guidance sampled 3-hourly and
take the max over the target local day. Human editing adds a small
amount of skill and hourly sampling catches slightly higher peaks, so
this backtest is mildly PESSIMISTIC versus live behavior — the safe
direction for a go/no-go decision.

Usage:
    uv run python scripts/backtest.py [--start 2025-01-01] [--end 2026-07-28]
"""

from __future__ import annotations

import argparse
import csv
import io
import json
import sys
from collections import defaultdict
from dataclasses import replace
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path
from zoneinfo import ZoneInfo

import requests

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from kalshi_bot.ensemble import (  # noqa: E402
    EnsembleCorrection,
    fit_ensemble_correction,
    probability_from_ensemble,
)
from kalshi_bot.evaluation import (  # noqa: E402
    CALIBRATION_MINIMUM,
    CALIBRATION_THRESHOLD,
    GreaterThan,
    WeatherObservation,
    brier_score,
    climatology_brier_score,
    expected_calibration_error,
    probability_from_empirical_errors,
    split_by_issue_time,
)

CACHE = Path(__file__).resolve().parents[1] / ".backtest_cache"

# Kalshi weather series -> (IEM network, IEM station id, local timezone).
# Station ids mirror weather.py's WEATHER_RULES.
STATIONS = {
    "KNYC": ("NY_ASOS", "NYC", "America/New_York"),
    "KMDW": ("IL_ASOS", "MDW", "America/Chicago"),
    "KMIA": ("FL_ASOS", "MIA", "America/New_York"),
    "KAUS": ("TX_ASOS", "AUS", "America/Chicago"),
}

# Strike ladder offsets relative to the forecast high. Kalshi lists a
# ladder of integer strikes around expectations; sweeping offsets is what
# lets this backtest probe the 40-60% probability zone that live data has
# not yet produced a single resolved sample in.
STRIKE_OFFSETS = range(-6, 7)

LEAD_BUCKETS = (0, 1, 2)


def _get(url: str, params: dict, cache_key: str) -> str:
    CACHE.mkdir(exist_ok=True)
    cached = CACHE / cache_key
    if cached.exists():
        return cached.read_text()
    response = requests.get(url, params=params, timeout=300)
    response.raise_for_status()
    cached.write_text(response.text)
    return response.text


def fetch_observed(station: str, start: date, end: date) -> dict[date, int]:
    """Observed daily max temperature (F) keyed by local calendar date."""
    network, iem_id, _ = STATIONS[station]
    text = _get(
        "https://mesonet.agron.iastate.edu/cgi-bin/request/daily.py",
        {
            "network": network, "stations": iem_id,
            "year1": start.year, "month1": start.month, "day1": start.day,
            "year2": end.year, "month2": end.month, "day2": end.day,
            "format": "comma",
        },
        f"obs_{station}_{start}_{end}.csv",
    )
    observed: dict[date, int] = {}
    for row in csv.DictReader(io.StringIO(text)):
        raw = row.get("max_temp_f")
        if not raw or raw in ("None", "M"):
            continue
        try:
            observed[date.fromisoformat(row["day"])] = int(round(float(raw)))
        except ValueError:
            continue
    return observed


def fetch_forecasts(station: str, start: date, end: date,
                    model: str = "NBS") -> dict[tuple[date, int], tuple[datetime, int]]:
    """Forecast high per (target_date, lead_bucket).

    Mirrors the live path: take the max forecast temperature across the
    target date in the station's LOCAL timezone, exactly as
    weather.get_target_day_forecast does with NWS hourly periods.
    Keeps the latest model run within each lead bucket, matching the
    bot's use of a fresh (<6h old) forecast.
    """
    _, _, tz_name = STATIONS[station]
    local_zone = ZoneInfo(tz_name)
    text = _get(
        "https://mesonet.agron.iastate.edu/cgi-bin/request/mos.py",
        {
            "station": station, "model": model,
            "sts": f"{start.isoformat()}T00:00Z",
            "ets": f"{end.isoformat()}T00:00Z",
            "format": "csv",
        },
        f"mos_{model}_{station}_{start}_{end}.csv",
    )

    # Use the guidance's OWN daily max/min field (NBS `txn`, GFS `n_x`).
    #
    # Do NOT reconstruct the high as max() of the 3-hourly `tmp` rows: that
    # sampling misses the afternoon peak by ~2-4F, and because the miss is
    # one-directional it manufactures a phantom warm bias. The empirical
    # error model then "learns" that actuals run hot versus forecast and
    # becomes badly overconfident on above-strike outcomes.
    #
    # Convention: a txn valid in the local evening is that local day's
    # daytime MAX; one valid in the local morning is the overnight MIN.
    # `xnd` is the blend's own standard deviation for the daily max/min —
    # the per-day uncertainty the ensemble model needs.
    peaks: dict[tuple[datetime, date], tuple[int, float]] = {}
    for row in csv.DictReader(io.StringIO(text)):
        raw_temp = (row.get("txn") or row.get("n_x") or "").strip()
        if not raw_temp:
            continue
        try:
            temp = int(round(float(raw_temp)))
            runtime = datetime.fromisoformat(row["runtime"]).replace(tzinfo=timezone.utc)
            ftime = datetime.fromisoformat(row["ftime"]).replace(tzinfo=timezone.utc)
        except (ValueError, KeyError):
            continue
        try:
            spread = float((row.get("xnd") or "").strip())
        except ValueError:
            spread = 0.0
        local = ftime.astimezone(local_zone)
        if local.hour < 12:
            continue  # overnight minimum, not the daytime max
        peaks[(runtime, local.date())] = (temp, spread)

    best: dict[tuple[date, int], tuple[datetime, int, float]] = {}
    for (runtime, target), (temp, spread) in peaks.items():
        lead = (target - runtime.astimezone(local_zone).date()).days
        if lead not in LEAD_BUCKETS:
            continue
        key = (target, lead)
        # latest run in the bucket wins (freshest forecast, as live)
        if key not in best or runtime > best[key][0]:
            best[key] = (runtime, temp, spread)
    return best


def build_observations(
    station: str, start: date, end: date
) -> tuple[list[WeatherObservation], dict[str, float]]:
    """Returns (observations, spread-by-ticker).

    WeatherObservation is the bot's frozen type and has no spread field, so
    the per-day ensemble spread rides alongside keyed by candidate_ticker.
    """
    observed = fetch_observed(station, start, end)
    forecasts = fetch_forecasts(station, start, end)
    observations: list[WeatherObservation] = []
    spreads: dict[str, float] = {}
    for (target, lead), (runtime, forecast_high, spread) in forecasts.items():
        actual = observed.get(target)
        if actual is None:
            continue
        for offset in STRIKE_OFFSETS:
            strike = GreaterThan(forecast_high + offset)
            ticker = f"BT-{station}-{target}-{lead}-{offset}"
            spreads[ticker] = spread
            observations.append(WeatherObservation(
                station=station,
                target_date=target,
                forecast_issued_at=runtime,
                forecast_high=forecast_high,
                model_probability=None,
                candidate_ticker=ticker,
                rule_text_hash="backtest",
                strike=strike,
                final_reported_high=actual,
                final_yes_outcome=strike.resolves_yes(actual),
            ))
    return observations, spreads


def evaluate_cell(observations: list[WeatherObservation],
                  spreads: dict[str, float] | None = None,
                  model: str = "empirical") -> dict | None:
    """Run the bot's own gate arithmetic over one (station, lead) cell."""
    resolved = [o for o in observations if o.resolved]
    if len(resolved) < CALIBRATION_MINIMUM:
        return None
    training, holdout = split_by_issue_time(resolved)
    if not training or not holdout:
        return None

    if model == "empirical":
        scored = tuple(
            replace(o, model_probability=probability_from_empirical_errors(
                o.forecast_high, o.strike, training))
            for o in holdout
        )
    else:
        spreads = spreads or {}
        correction = EnsembleCorrection()
        if model == "ensemble_calibrated":
            # Fit on training only — one sample per distinct forecast day,
            # since the strike ladder repeats the same day 13 times and
            # would otherwise fake a 13x larger training set.
            seen: set[tuple[date, datetime]] = set()
            samples = []
            for o in training:
                key = (o.target_date, o.forecast_issued_at)
                if key in seen:
                    continue
                seen.add(key)
                samples.append((o.forecast_high,
                                spreads.get(o.candidate_ticker, 0.0),
                                o.final_reported_high))
            correction = fit_ensemble_correction(samples)
        scored = tuple(
            replace(o, model_probability=probability_from_ensemble(
                o.forecast_high, spreads.get(o.candidate_ticker, 0.0),
                o.strike, correction))
            for o in holdout
        )
    ece = expected_calibration_error(scored, bins=5)
    brier = brier_score(scored)
    climo = climatology_brier_score(training, holdout)
    return {
        "resolved": len(resolved),
        "train": len(training),
        "holdout": len(holdout),
        "ece": ece,
        "brier": brier,
        "climatology_brier": climo,
        "passes_ece": ece <= CALIBRATION_THRESHOLD,
        "beats_climatology": brier < climo,
        "scored": scored,
    }


def reliability_table(scored) -> list[tuple[str, int, Decimal, Decimal]]:
    """Predicted vs realized by probability band — the honest calibration view."""
    bands = [(Decimal("0"), Decimal("0.1")), (Decimal("0.1"), Decimal("0.25")),
             (Decimal("0.25"), Decimal("0.4")), (Decimal("0.4"), Decimal("0.6")),
             (Decimal("0.6"), Decimal("0.75")), (Decimal("0.75"), Decimal("0.9")),
             (Decimal("0.9"), Decimal("1.01"))]
    rows = []
    for lo, hi in bands:
        group = [o for o in scored if lo <= o.model_probability < hi]
        if not group:
            continue
        predicted = sum((o.model_probability for o in group), Decimal("0")) / len(group)
        realized = sum(Decimal(int(o.final_yes_outcome)) for o in group) / len(group)
        rows.append((f"{lo:.2f}-{hi:.2f}", len(group), predicted, realized))
    return rows


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--start", default="2025-01-01")
    parser.add_argument("--end", default="2026-07-28")
    parser.add_argument("--model", default="empirical",
                        choices=["empirical", "ensemble_raw", "ensemble_calibrated"])
    args = parser.parse_args()
    start, end = date.fromisoformat(args.start), date.fromisoformat(args.end)

    print(f"Model: {args.model}")
    print(f"Backtest window: {start} -> {end}")
    print(f"Gate: >={CALIBRATION_MINIMUM} resolved/cell, ECE <= {CALIBRATION_THRESHOLD}, "
          f"Brier < climatology\n")

    all_scored = []
    summary = []
    for station in STATIONS:
        try:
            observations, spreads = build_observations(station, start, end)
        except Exception as exc:  # network/data issues shouldn't kill the run
            print(f"{station}: FETCH FAILED — {exc}")
            continue
        by_lead = defaultdict(list)
        for o in observations:
            lead = (o.target_date - o.forecast_issued_at.date()).days
            by_lead[lead].append(o)
        for lead in sorted(by_lead):
            result = evaluate_cell(by_lead[lead], spreads, args.model)
            if result is None:
                print(f"{station} lead={lead}: insufficient ({len(by_lead[lead])} obs)")
                continue
            verdict = "PASS" if (result["passes_ece"] and result["beats_climatology"]) else "FAIL"
            print(f"{station} lead={lead}: n={result['resolved']:>5} "
                  f"ECE={result['ece']:.4f} Brier={result['brier']:.4f} "
                  f"climo={result['climatology_brier']:.4f}  {verdict}")
            summary.append((station, lead, result, verdict))
            all_scored.extend(result["scored"])

    if all_scored:
        print("\n=== Pooled reliability (predicted vs realized) ===")
        print(f"{'band':>12} {'n':>7} {'predicted':>11} {'realized':>10} {'gap':>8}")
        for band, n, predicted, realized in reliability_table(all_scored):
            print(f"{band:>12} {n:>7} {predicted:>11.3f} {realized:>10.3f} "
                  f"{abs(predicted - realized):>8.3f}")
        passing = sum(1 for *_, v in summary if v == "PASS")
        print(f"\nCells passing the live gate: {passing}/{len(summary)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
