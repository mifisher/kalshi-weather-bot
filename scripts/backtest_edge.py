"""Walk-forward P&L backtest against real historical Kalshi prices.

The calibration backtest (scripts/backtest.py) shows the model beats a
climatology baseline. That is NOT the bar for making money — the bar is
beating the price other traders are quoting. This script answers that:
at each historical decision point, would the bot's model have found a
positive post-fee edge, and would taking it have made money?

No lookahead: for each target date, the model is trained only on
observations whose target dates strictly precede it.

Optimism to keep in mind when reading results: this assumes a passive
order resting at the best bid always fills. In reality it fills only
when someone crosses to you — and adverse selection means you are most
likely to get filled precisely when you are wrong. Treat the P&L here
as an upper bound.

Usage:
    uv run python scripts/backtest_edge.py
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from collections import defaultdict
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path

import requests

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from backtest import STATIONS, build_observations  # noqa: E402
from kalshi_bot.domain import MICROCENTS_PER_CENT, MICROCENTS_PER_DOLLAR  # noqa: E402
from kalshi_bot.ensemble import (  # noqa: E402
    EnsembleCorrection,
    fit_ensemble_correction,
    probability_from_ensemble,
)
from kalshi_bot.evaluation import (  # noqa: E402
    GreaterThan,
    LessThanOrEqual,
    _net_edge_microcents,
    probability_from_empirical_errors,
)
from kalshi_bot.fees import fee_cents  # noqa: E402

PROD = "https://api.elections.kalshi.com/trade-api/v2"
SERIES = {"KXHIGHNY": "KNYC", "KXHIGHCHI": "KMDW",
          "KXHIGHMIA": "KMIA", "KXHIGHAUS": "KAUS"}

CACHE = Path(__file__).resolve().parents[1] / ".backtest_cache" / "kalshi"
_LAST_CALL = [0.0]
MIN_INTERVAL = 0.35  # public endpoint; stay well under the rate limit
TRAINING_DAYS = 0


def api_get(path: str, params: dict, cache_key: str) -> dict | None:
    """Throttled, cached, retrying GET against the public Kalshi API."""
    CACHE.mkdir(parents=True, exist_ok=True)
    cached = CACHE / f"{cache_key}.json"
    if cached.exists():
        try:
            return json.loads(cached.read_text())
        except json.JSONDecodeError:
            pass
    for attempt in range(5):
        wait = MIN_INTERVAL - (time.monotonic() - _LAST_CALL[0])
        if wait > 0:
            time.sleep(wait)
        _LAST_CALL[0] = time.monotonic()
        response = requests.get(f"{PROD}{path}", params=params, timeout=60)
        if response.status_code == 429:
            time.sleep(2 ** attempt)
            continue
        if response.status_code == 404:
            return None
        try:
            response.raise_for_status()
        except requests.RequestException:
            return None
        payload = response.json()
        cached.write_text(json.dumps(payload))
        return payload
    return None


def settled_markets(series: str, pages: int = 3) -> list[dict]:
    out, cursor = [], ""
    for page in range(pages):
        params = {"series_ticker": series, "status": "settled", "limit": 200}
        if cursor:
            params["cursor"] = cursor
        payload = api_get("/markets", params, f"settled_{series}_{page}")
        if payload is None:
            break
        out.extend(payload.get("markets", []))
        cursor = payload.get("cursor") or ""
        if not cursor:
            break
    return out


def decision_quote(series: str, ticker: str, close_time: str) -> tuple[int, int] | None:
    """Best (yes_bid, yes_ask) in cents at the bot's decision window.

    The live gate refuses markets within 12h of close, so the latest
    legal decision point is ~12h out. Sample [close-30h, close-12h] and
    take the last candle — the most informed still-legal moment.
    """
    try:
        close = datetime.fromisoformat(close_time.replace("Z", "+00:00"))
    except ValueError:
        return None
    start = int((close - timedelta(hours=30)).timestamp())
    end = int((close - timedelta(hours=12)).timestamp())
    payload = api_get(
        f"/series/{series}/markets/{ticker}/candlesticks",
        {"start_ts": start, "end_ts": end, "period_interval": 60},
        f"candles_{ticker}",
    )
    if payload is None:
        return None
    candles = payload.get("candlesticks", [])
    for candle in reversed(candles):
        try:
            bid = round(float(candle["yes_bid"]["close_dollars"]) * 100)
            ask = round(float(candle["yes_ask"]["close_dollars"]) * 100)
        except (KeyError, TypeError, ValueError):
            continue
        if 0 < bid < 100 and 0 < ask < 100 and bid <= ask:
            return bid, ask
    return None


def market_strike(market: dict):
    floor_strike, cap_strike = market.get("floor_strike"), market.get("cap_strike")
    if floor_strike is not None and cap_strike is None:
        return GreaterThan(int(floor_strike))
    if cap_strike is not None and floor_strike is None:
        return LessThanOrEqual(int(cap_strike))
    return None  # brackets: skip, keeps the comparison clean


def main() -> int:
    global TRAINING_DAYS
    parser = argparse.ArgumentParser()
    parser.add_argument("--training-days", type=int, default=0,
                        help="rolling training window in days (0 = all history)")
    parser.add_argument("--model", default="empirical",
                        choices=["empirical", "ensemble_raw", "ensemble_calibrated"])
    args = parser.parse_args()
    TRAINING_DAYS = args.training_days
    print(f"Model: {args.model} | training window: {TRAINING_DAYS or 'all history'} days")
    print("Walk-forward edge backtest vs real Kalshi prices")
    print("Passive fills assumed to always execute — results are an UPPER BOUND.\n")

    # Historical forecast/outcome pool per station, for model training.
    pool: dict[str, list] = {}
    spread_by_ticker: dict[str, float] = {}
    spread_for: dict[tuple[str, date], float] = {}
    for station in STATIONS:
        try:
            observations, station_spreads = build_observations(
                station, date(2025, 6, 1), date(2026, 7, 28))
            pool[station] = observations
            spread_by_ticker.update(station_spreads)
        except Exception as exc:
            print(f"{station}: forecast fetch failed — {exc}")
    by_station_date: dict[str, dict[date, list]] = {
        s: defaultdict(list) for s in pool}
    forecast_for: dict[tuple[str, date], int] = {}
    for station, observations in pool.items():
        for o in observations:
            lead = (o.target_date - o.forecast_issued_at.date()).days
            by_station_date[station][o.target_date].append(o)
            if lead == 1:
                forecast_for[(station, o.target_date)] = o.forecast_high
                spread_for[(station, o.target_date)] = spread_by_ticker.get(
                    o.candidate_ticker, 0.0)

    trades, skipped_no_quote, skipped_no_forecast = [], 0, 0
    for series, station in SERIES.items():
        if station not in pool:
            continue
        for market in settled_markets(series):
            result = market.get("result")
            if result not in ("yes", "no"):
                continue
            strike = market_strike(market)
            if strike is None:
                continue
            try:
                target = datetime.strptime(
                    market["ticker"].split("-")[1], "%y%b%d").date()
            except (ValueError, IndexError):
                continue
            forecast_high = forecast_for.get((station, target))
            if forecast_high is None:
                skipped_no_forecast += 1
                continue
            quote = decision_quote(series, market["ticker"], market.get("close_time", ""))
            if quote is None:
                skipped_no_quote += 1
                continue
            yes_bid, yes_ask = quote

            # Walk-forward training: strictly earlier target dates only.
            # TRAINING_DAYS limits how far back — motivated by the regime
            # shift found in scripts/backtest.py, where a stale forecast
            # bias poisons the error distribution.
            earliest = target - timedelta(days=TRAINING_DAYS) if TRAINING_DAYS else None
            training = [
                o for d, obs in by_station_date[station].items()
                if d < target and (earliest is None or d >= earliest)
                for o in obs if o.resolved
            ]
            if len(training) < 100:
                continue
            if args.model == "empirical":
                probability = probability_from_empirical_errors(
                    forecast_high, strike, training)
            else:
                correction = EnsembleCorrection()
                if args.model == "ensemble_calibrated":
                    seen, samples = set(), []
                    for o in training:
                        key = (o.target_date, o.forecast_issued_at)
                        if key in seen:
                            continue
                        seen.add(key)
                        samples.append((o.forecast_high,
                                        spread_by_ticker.get(o.candidate_ticker, 0.0),
                                        o.final_reported_high))
                    correction = fit_ensemble_correction(samples)
                probability = probability_from_ensemble(
                    forecast_high, spread_for.get((station, target), 0.0),
                    strike, correction)

            # Mirror the bot's passive options: buy yes at the bid, or buy
            # no at the no-bid (= 100 - yes_ask).
            options = []
            yes_price_micro = yes_bid * MICROCENTS_PER_CENT
            options.append(("buy_yes", yes_bid,
                            _net_edge_microcents(probability, yes_price_micro)))
            no_bid = 100 - yes_ask
            no_price_micro = no_bid * MICROCENTS_PER_CENT
            options.append(("buy_no", no_bid,
                            _net_edge_microcents(Decimal(1) - probability, no_price_micro)))
            side, price_cents, edge = max(options, key=lambda o: o[2])
            if edge <= 0:
                continue

            won = (result == "yes") if side == "buy_yes" else (result == "no")
            pnl = (100 if won else 0) - price_cents - fee_cents(price_cents, 1)
            trades.append({"station": station, "target": target, "side": side,
                           "price": price_cents, "prob": probability,
                           "won": won, "pnl": pnl, "edge": edge})

    if not trades:
        print("No positive-edge trades found in the sample.")
        print(f"(skipped: {skipped_no_quote} no quote, {skipped_no_forecast} no forecast)")
        return 0

    total = sum(t["pnl"] for t in trades)
    wins = sum(1 for t in trades if t["won"])
    print(f"Trades taken:        {len(trades)}")
    print(f"Win rate:            {wins}/{len(trades)} = {wins/len(trades)*100:.1f}%")
    print(f"Total P&L:           ${total/100:+.2f} over {len(trades)} 1-contract trades")
    print(f"Avg P&L per trade:   {total/len(trades):+.2f} cents")
    expected = sum(t["edge"] for t in trades) / len(trades) / MICROCENTS_PER_CENT
    print(f"Model-expected edge: {expected:+.2f} cents/trade")
    print(f"(skipped: {skipped_no_quote} no quote, {skipped_no_forecast} no forecast)\n")

    print(f"{'station':<9}{'n':>5}{'win%':>8}{'tot c':>9}{'avg c':>8}")
    for station in sorted({t["station"] for t in trades}):
        group = [t for t in trades if t["station"] == station]
        gt = sum(t["pnl"] for t in group)
        gw = sum(1 for t in group if t["won"])
        print(f"{station:<9}{len(group):>5}{gw/len(group)*100:>7.0f}%{gt:>9}{gt/len(group):>8.1f}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
