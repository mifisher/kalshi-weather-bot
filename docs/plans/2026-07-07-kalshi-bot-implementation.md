# Kalshi Trading Bot Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Autonomous Kalshi trading bot: deterministic Python risk/execution layer with hard-coded guardrails, a scheduled Claude decision layer, SQLite journal, paper trading on Kalshi demo first.

**Architecture:** Two layers. (1) Deterministic Python talks to the Kalshi REST API (RSA-PSS signed requests) and enforces risk limits in code the LLM cannot override. (2) A scheduled decision run gathers candidates (NOAA weather model edge + configured market series), asks Claude (`claude-opus-4-8` via `client.messages.parse` structured output) for trade decisions, validates each against the risk engine, places limit orders, and journals everything to SQLite.

**Tech Stack:** Python 3.14, uv, requests, cryptography (RSA-PSS), anthropic + pydantic (structured decisions), sqlite3 (stdlib), pytest.

## Global Constraints

- Kalshi base URLs: demo `https://demo-api.kalshi.co` + prefix `/trade-api/v2`; prod `https://api.elections.kalshi.com` + prefix `/trade-api/v2`. Sign `{timestamp_ms}{METHOD}{prefix+path}` (no query string) with RSA-PSS/SHA-256, salt length = digest length; headers `KALSHI-ACCESS-KEY`, `KALSHI-ACCESS-SIGNATURE` (base64), `KALSHI-ACCESS-TIMESTAMP`.
- Kalshi fee per fill: `ceil(0.07 × count × P × (1−P))` rounded up to the next cent, P in dollars.
- Risk limits (fractions of current equity): max 10% per market, max 50% deployed, 10% daily loss → 24h halt, 30% drawdown from peak → permanent halt. Limit orders only. `HALT` file in repo root stops all trading.
- All money values are integer cents. All timestamps UTC ISO 8601.
- Anthropic: model `claude-opus-4-8`, structured output via `client.messages.parse(..., output_format=DecisionBatch)`.
- Secrets only in `.env` (gitignored); `.env.example` documents required vars: `KALSHI_ENV`, `KALSHI_API_KEY_ID`, `KALSHI_PRIVATE_KEY_PATH`, `ANTHROPIC_API_KEY`.
- Package layout: `src/kalshi_bot/`, tests in `tests/`, runnable via `uv run`.

---

### Task 1: Scaffold

**Files:** Create `pyproject.toml`, `.gitignore`, `.env.example`, `README.md`, `src/kalshi_bot/__init__.py`, `tests/test_scaffold.py`.

- [ ] `git init`, write pyproject with deps (`requests`, `cryptography`, `anthropic`, `pydantic`, `python-dotenv`) and dev deps (`pytest`), package = `src/kalshi_bot`.
- [ ] `uv sync` then `uv run pytest` passes a trivial import test.
- [ ] Commit.

### Task 2: Fees + config

**Files:** Create `src/kalshi_bot/fees.py`, `src/kalshi_bot/config.py`, `tests/test_fees.py`, `tests/test_config.py`.

**Produces:** `fee_cents(price_cents: int, count: int) -> int`; `expected_edge_cents(prob: float, price_cents: int, count: int) -> int` (EV of buying at price given prob, minus fee); `Limits` dataclass (`max_market_frac=0.10, max_deployed_frac=0.50, daily_loss_frac=0.10, max_drawdown_frac=0.30, min_edge_cents_per_contract=3`); `Settings.load()` reading env (env name → base_url/prefix, key id, private key path, anthropic key, home dir).

- [ ] Tests: `fee_cents(50, 1) == 2` (0.07·0.5·0.5 = 1.75¢ → 2), `fee_cents(50, 100) == 175`, `fee_cents(5, 100) == 34` (ceil(33.25)=34), `fee_cents(99, 1) == 1`; `expected_edge_cents(0.60, 50, 1) == 60 - 50 - fee = 8`; `Settings.load` maps `KALSHI_ENV=demo` → demo base URL and raises on missing vars.
- [ ] Implement: `fee_cents = math.ceil(7 * count * pc * (100 - pc) / 10000)`; run tests; commit.

### Task 3: Kalshi client

**Files:** Create `src/kalshi_bot/kalshi_client.py`, `tests/test_kalshi_client.py`, `scripts/smoke_demo.py`.

**Produces:** `KalshiClient(base_url, prefix, key_id, private_key_pem)` with `.get_markets(**params)`, `.get_market(ticker)`, `.get_balance()`, `.get_positions()`, `.get_resting_orders()`, `.create_order(ticker, action, side, count, price_cents, client_order_id)` (type=limit, `yes_price`/`no_price` per side), `.cancel_order(order_id)`. `_sign(ts_ms, method, path)` per Global Constraints.

- [ ] Test signing: generate throwaway RSA key with `cryptography`, call `_sign`, verify with the public key using PSS(MGF1(SHA256), salt=DIGEST_LENGTH) over `f"{ts}{method}{path}"`.
- [ ] Test requests: patch `requests.Session.request`; assert URL join (`base+prefix+path`), auth headers present, query params NOT in signed path, order body shape (`{"ticker","action","side","count","type":"limit","yes_price"|"no_price","client_order_id"}`), and that non-2xx raises `KalshiAPIError` with status + body.
- [ ] Implement; run tests.
- [ ] `scripts/smoke_demo.py`: loads Settings, prints balance + first 5 open markets against the demo env (manual step, requires demo API keys — skip gracefully with a clear message if creds absent).
- [ ] Commit.

### Task 4: Journal (SQLite)

**Files:** Create `src/kalshi_bot/journal.py`, `tests/test_journal.py`.

**Produces:** `Journal(db_path)` with schema init; `record_decision(run_id, d: dict, status, reject_reason=None) -> int`; `record_order(...)`; `record_snapshot(balance_cents, positions_value_cents)`; `equity_peak_cents()`; `equity_at_day_start_cents(today_utc_date)`; `latest_equity_cents()`; `set_flag(name, value)` / `get_flag(name)` (for `permanent_halt`, `halt_until`); `decisions_for_report(date)`.

- [ ] Tests: round-trip each; snapshot math (peak = max over snapshots; day-start = first snapshot of the UTC day, falling back to previous day's last); flags persist across reconnect.
- [ ] Implement with stdlib `sqlite3`, `PRAGMA journal_mode=WAL`; run tests; commit.

### Task 5: Risk engine (the guardrails — most thorough tests)

**Files:** Create `src/kalshi_bot/risk.py`, `tests/test_risk.py`.

**Consumes:** `Limits`, `Journal`, `fee_cents`.
**Produces:** `RiskEngine(limits, journal, halt_file: Path)` with `pre_run_check(equity_cents) -> (ok, reason)` (halt file / permanent halt / halt_until / daily-loss / drawdown checks; sets flags when tripped) and `check(decision, equity_cents, positions: dict[ticker, cost_cents], resting_cost_cents) -> (ok, reason)`.

- [ ] Tests (each rule independently):
  - HALT file present → pre_run fails "kill switch".
  - `permanent_halt` flag → pre_run fails.
  - equity < (1−daily_loss_frac)·day_start → pre_run fails and sets `halt_until` ≈ now+24h; a later run before that time also fails.
  - equity < (1−max_drawdown_frac)·peak → pre_run fails and sets `permanent_halt`.
  - buy cost (price·count + fee) pushing one market above 10% of equity → check fails "per-market cap" (includes existing position cost in that ticker).
  - total deployed (positions + resting + this order) above 50% → fails "total exposure".
  - price outside 1..99, count ≤ 0, or count > 1000 → fails "sanity".
  - sell/close decisions bypass exposure caps but still sanity-checked.
  - a valid small buy passes.
- [ ] Implement; run tests; commit.

### Task 6: Weather model (NOAA)

**Files:** Create `src/kalshi_bot/weather.py`, `tests/test_weather.py`.

**Produces:** `get_forecast_high(lat, lon, session) -> float` (api.weather.gov `/points/{lat},{lon}` → `properties.forecast` URL → first daytime period temperature °F); `prob_above(forecast, threshold, sigma=3.0)` and `prob_between(forecast, lo, hi, sigma=3.0)` using the normal CDF (`math.erf`); `CITY_SERIES` config: `{"KXHIGHNY": (40.7831, -73.9712), "KXHIGHCHI": (41.995, -87.9336), "KXHIGHMIA": (25.7959, -80.2870), "KXHIGHAUS": (30.1975, -97.6664), "KXHIGHDEN": (39.8561, -104.6737)}` (series tickers verified against live demo listings in Task 9's smoke run; treat as config, not truth).

- [ ] Tests: probability math (`prob_above(f, f) ≈ 0.5`, monotonicity, `prob_between` sums with tails to 1); NWS client with mocked responses (two-hop fetch, picks `isDaytime` period).
- [ ] Implement; run tests; commit.

### Task 7: Market scanner

**Files:** Create `src/kalshi_bot/scanner.py`, `tests/test_scanner.py`.

**Consumes:** `KalshiClient`, `weather`, `fees`.
**Produces:** `scan(client, session) -> list[Candidate]` where `Candidate` is a dict: `{ticker, title, yes_bid, yes_ask, no_bid, no_ask, volume, close_time, kind: "weather"|"watch", model_prob (weather only), edge_yes_cents, edge_no_cents (weather only), floor_strike, cap_strike}`. Weather candidates: for each series in `CITY_SERIES`, fetch today's open markets (`get_markets(series_ticker=..., status="open")`), compute `model_prob` from strikes (`floor_strike`/`cap_strike` on the market object; between → `prob_between`, above → `prob_above`, below → 1−`prob_above`), and edge after fees at the current ask. Watch candidates: markets from `Settings.watch_series` (default a small politics/econ list) sorted by volume, top 15, no model prob (Claude judges these).

- [ ] Tests with a stubbed client: weather market with strikes gets a `model_prob` and correct edge sign; markets missing prices are skipped; watch list capped at 15.
- [ ] Implement; run tests; commit.

### Task 8: Decision layer (Claude)

**Files:** Create `src/kalshi_bot/decide.py`, `tests/test_decide.py`.

**Produces:** Pydantic models `TradeDecision(ticker, action: Literal["buy","sell"], side: Literal["yes","no"], price_cents: int, count: int, confidence: float, thesis: str)` and `DecisionBatch(decisions: list[TradeDecision], notes: str)`; `build_prompt(equity_cents, positions, candidates, limits) -> str`; `decide(anthropic_client, prompt) -> DecisionBatch` using `client.messages.parse(model="claude-opus-4-8", max_tokens=16000, output_format=DecisionBatch, messages=[...])` returning `.parsed_output`, with a system prompt stating: paper/real money context, fee formula, only limit orders, prefer weather edges > `min_edge_cents_per_contract` after fees, fade longshots only with clear rationale, empty decision list is a good answer when no edge exists.

- [ ] Tests: `build_prompt` includes equity, each candidate line, and the hard limits; `decide` with a mocked client returns the parsed batch; a `DecisionBatch` with an out-of-range price fails pydantic validation (add field validators: 1 ≤ price_cents ≤ 99, 1 ≤ count ≤ 1000, 0 ≤ confidence ≤ 1).
- [ ] Implement; run tests; commit.

### Task 9: Orchestrator + executor

**Files:** Create `src/kalshi_bot/run.py`, `src/kalshi_bot/executor.py`, `tests/test_executor.py`, `tests/test_run.py`.

**Consumes:** everything above.
**Produces:** `execute(decisions, risk, client, journal, equity_cents, positions_cost, resting_cost, dry_run) -> summary dict` — for each decision: risk-check → journal `rejected` or place order (`client.create_order`, `client_order_id=uuid4().hex`) → journal `placed`/`error`; dry_run journals `dry_run` and places nothing. `run.main()` CLI: `--dry-run`, `--env demo|prod` (default env var): load settings → pre_run_check (halt → log + exit 0 with reason) → snapshot equity (balance + position market value from positions payload) → scan → decide → execute → append run summary to journal + stdout. Any unhandled exception → journal error row + exit 1.
- [ ] Tests: executor with stubbed risk/client (one pass → order placed + journaled; one rejected → journaled with reason, no order; dry-run → no client calls); `run.main(["--dry-run"])` wired with stubbed layers completes and writes a snapshot.
- [ ] Implement; run tests.
- [ ] Manual gate: `uv run python -m kalshi_bot.run --dry-run --env demo` with real demo creds — verify markets fetched, Claude call succeeds, decisions journaled, zero orders. Then without `--dry-run` on demo: verify a resting order appears in the demo UI.
- [ ] Commit.

### Task 10: Reporting + scheduling + ops

**Files:** Create `src/kalshi_bot/report.py`, `tests/test_report.py`, `scripts/com.michael.kalshibot.plist` (launchd), README sections.

- [ ] `report.py`: `daily_report(journal, date) -> str` markdown (equity, day P&L, decisions taken/rejected with theses, open positions); `run.py --report` prints it and writes `reports/YYYY-MM-DD.md`.
- [ ] Tests: report contains equity line, one placed and one rejected decision from a seeded journal.
- [ ] Scheduling (paper phase, Mac): launchd plist running `uv run python -m kalshi_bot.run --env demo` at 13:00, 17:00, 21:00 UTC + `--report` at 23:30 UTC; README documents `launchctl load` and the VPS (cron) equivalent for the live phase.
- [ ] README: setup, kill switch (`touch HALT`), phase gates from the design doc, how to read reports.
- [ ] Commit.

## Self-review notes

- Spec coverage: weather strategy (T6/T7), longshot fade + news judgment (T8 prompt over watch candidates), consistency-arb deferred (per design, "later"); risk guardrails all in T5; journal/report T4/T10; demo-first via `KALSHI_ENV=demo` default.
- Type consistency: money is int cents everywhere; `Candidate` dict keys fixed in T7 and consumed verbatim in T8 prompt builder; `TradeDecision` fields match executor/order body mapping (`side`→`yes_price`/`no_price`).
- Deliberately excluded (YAGNI): WebSocket feeds, position-close automation beyond Claude-issued sells, Polymarket, multi-model routing.
