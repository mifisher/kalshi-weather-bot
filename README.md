# kalshi-weather-bot

An autonomous trading bot for [Kalshi](https://kalshi.com) daily
high-temperature markets. It pulls National Weather Service forecasts, converts
them into contract probabilities, checks each candidate for edge after fees, and
places orders through a deterministic execution and risk layer.

Written in Python, demo-only by default, with 196 tests.

---

## What it does

On each scheduled run the bot:

1. **Reconciles** against the exchange — balance, positions, resting orders,
   settlements — so every decision starts from confirmed state rather than
   assumed state.
2. **Scans** open weather markets and matches each one to its resolving
   observation station by parsing the contract's own rules text.
3. **Forecasts** the daily high from NWS gridpoint data and converts it to a
   probability for each contract's strike.
4. **Evaluates** whether the model's probability beats the quoted price by
   enough to clear Kalshi's fees plus a two-tick reserve.
5. **Executes** at most one passive limit order per run, if and only if every
   risk check passes.
6. **Journals** everything — including rejected candidates and the reason for
   each rejection — to SQLite.

## Architecture

Two layers, deliberately separated so a bad model cannot become a bad trade.

**Execution and risk (deterministic).** Handles Kalshi API access with RSA-PSS
request signing, and enforces limits in code that the model has no ability to
override:

| guardrail | limit |
|---|---|
| exposure per market | 10% of equity |
| total deployed | 50% of equity |
| daily loss | 10% → halt 24h |
| drawdown from peak | 30% → permanent halt |
| order types | limit orders only |
| kill switch | `touch HALT` |

**Evaluation.** Prices candidates and gates trading on demonstrated accuracy: a
market becomes tradeable only once its (station, lead-time) cell has ≥100
resolved observations, passes a five-bin expected-calibration-error check, and
beats a climatology Brier baseline. Two run modes — `collector` (records data,
never orders) and `demo_order` (one passive contract per run, behind a second
explicit environment flag).

Money is integer microcents throughout; no float touches a price. An earlier
revision used an LLM as the decision layer; it was replaced by the deterministic
evaluator, and that code remains in `decide.py` but is out of the run path.

## Backtesting

Two harnesses validate the model against history rather than waiting for live
data to accumulate:

```bash
uv run python scripts/backtest.py --model ensemble_raw       # calibration
uv run python scripts/backtest_edge.py --model ensemble_raw  # P&L vs real prices
```

`backtest.py` scores calibration and Brier against a climatology baseline.
`backtest_edge.py` runs walk-forward against **real historical Kalshi bid/ask**:
for each target date the model trains only on observations whose target dates
strictly precede it, then trades are priced at quotes actually available at the
time.

Both import and call the bot's own scoring functions rather than reimplementing
them, so a result from the harness reflects the same arithmetic the live gate
runs.

Three probability models are implemented and selectable:

- `empirical` — pooled historical forecast errors
- `ensemble_raw` — the forecast blend's own per-day spread (`xnd`)
- `ensemble_calibrated` — the above with bias and spread inflation fit on
  training data only

Data sources are free and public: Iowa Environmental Mesonet for observed daily
highs and archived NBS guidance, and Kalshi's public candlestick endpoint for
historical quotes.

## Results

Measured over 14 months of history across four stations:

- The model has real forecast skill — it beats a climatology baseline in 8 of 8
  station/lead-time cells, with Brier scores of 0.065–0.15 against ~0.25 for
  climatology.
- Calibration passes the gate for some cells (Miami, Austin) and fails for
  others whose forecast bias swings seasonally (NYC, Chicago).
- Against real historical quotes, none of the three probability models produced
  a positive return after fees. Each expected roughly +15 to +18¢ per trade and
  returned −3 to −4¢, across ~950 simulated trades.

The project was concluded at the demo stage on that evidence. No production
trading path is enabled in this repo, and it should not be treated as a
profitable strategy.

## Data notes

Two implementation details that materially affect results, recorded because they
are easy to get wrong with these data sources:

- **Use the guidance's own daily max/min field** (`txn` for NBS, `n_x` for GFS)
  rather than reconstructing the high as `max()` of 3-hourly temperature rows.
  The latter misses the afternoon peak one-directionally and introduces a ~2–3°F
  bias. Take the row valid in the local *evening*; a morning-valid row is the
  overnight minimum.
- **Forecast bias is not stationary.** It varies seasonally by roughly 3.5°F at
  some stations, so a model trained on all available history applies a stale
  correction. This is also why the bias-calibrated ensemble scores worse than
  the raw one.

## Running it

```bash
uv sync
cp .env.example .env                    # demo credentials
export NWS_CONTACT="you@example.com"    # api.weather.gov asks callers to identify themselves
uv run pytest
uv run python -m kalshi_bot.run --mode collector
uv run python -m kalshi_bot.run --status
```

Placing even a single demo order requires both `BOT_MODE=demo_order` and
`ALLOW_DEMO_ORDERS=true`.

## License

MIT — see [LICENSE](LICENSE). Published for educational and reference purposes;
not financial advice.
