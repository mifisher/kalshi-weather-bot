# Kalshi Demo Weather Rebuild Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Replace the current LLM-directed Kalshi demo trader with a demo-only, rule-aligned weather collector that reconciles exchange truth and permits an order only after explicit calibration gates pass.

**Architecture:** The first boundary is an immutable demo-only configuration gate. A fixed-point domain layer and extended Kalshi V2 client turn exchange responses into normalized portfolio, lifecycle, and settlement records. A collector persists rule-aligned weather forecasts and results, while deterministic risk and eligibility code keeps order submission disabled until validated data gates pass.

**Tech Stack:** Python 3.12+, `Decimal`, `zoneinfo`, `sqlite3`, `requests`, `pytest`, Kalshi Trade API V2, NWS API.

## Global Constraints

- Every write-capable command requires `KALSHI_ENV=demo` and an approved demo API base URL; no production override exists.
- All exchange fixed-point dollars and contract counts are parsed with `Decimal`, never `float`.
- Every money value stored in SQLite is an integer microcent; display conversion happens only in reports.
- Economic intent (`buy_yes`, `buy_no`, `reduce_yes`, `reduce_no`) is separate from a Kalshi V2 book side.
- The initial mode is `collector`; it submits no orders. A later demo-order mode may submit one post-only, one-contract order only after all eligibility gates pass.
- Unknown rule text, station, target date, stale forecast, insufficient book depth, or a failed calibration gate means no order.
- The system never invokes an LLM or scans macro-watch markets in this rebuild.
- `HALT` blocks every demo order/cancel write; it does not block reporting or reconciliation reads.

---

## File structure

| File | Responsibility |
|---|---|
| `src/kalshi_bot/config.py` | Demo-only settings, collection/order mode, hard limits. |
| `src/kalshi_bot/domain.py` | Fixed-point conversion and immutable exchange/economic records. |
| `src/kalshi_bot/kalshi_client.py` | Kalshi V2 reads, orderbook lookup, post-only/cancel-on-pause writes. |
| `src/kalshi_bot/journal.py` | SQLite schema, idempotent raw lifecycle and weather/evaluation records. |
| `src/kalshi_bot/portfolio.py` | Conservative marks, open-order reserve, and account snapshot calculation. |
| `src/kalshi_bot/reconcile.py` | Pull exchange state and persist orders, fills, settlements, and snapshots. |
| `src/kalshi_bot/weather.py` | Rule allowlist, local target-date extraction, hourly NWS forecast capture. |
| `src/kalshi_bot/scanner.py` | Deterministic daily-high candidates only. |
| `src/kalshi_bot/evaluation.py` | Calibration metrics, net-edge calculation, and eligibility gates. |
| `src/kalshi_bot/risk.py` | Signed economic exposure checks and reduction validation. |
| `src/kalshi_bot/executor.py` | Demo-only post-only order/cancel lifecycle. |
| `src/kalshi_bot/run.py` | Reconcile -> collect -> evaluate -> optional demo order orchestration. |
| `src/kalshi_bot/report.py` | Reconciled cash, marks, reserves, P&L, gates, and lifecycle report. |

### Task 1: Make configuration and command entrypoints demo-only

**Files:**
- Modify: `src/kalshi_bot/config.py:1-102`
- Modify: `src/kalshi_bot/run.py:1-103`
- Modify: `.env.example:1-16`
- Modify: `scripts/com.michael.kalshibot.plist:1-44`
- Test: `tests/test_config.py`
- Test: `tests/test_run.py`

**Interfaces:**
- Produces: `Settings.load(home: Path | None = None) -> Settings`
- Produces: `Settings.require_demo_write() -> None`
- Produces: `RunMode = Literal["collector", "demo_order"]`
- Consumed by: every command that can create or cancel an order.

- [ ] **Step 1: Write the failing configuration tests**

```python
def test_settings_refuse_any_non_demo_environment(monkeypatch, tmp_path):
    monkeypatch.setenv("KALSHI_ENV", "prod")
    monkeypatch.setenv("KALSHI_API_KEY_ID", "key")
    monkeypatch.setenv("KALSHI_PRIVATE_KEY_PATH", str(tmp_path / "key.pem"))
    with pytest.raises(RuntimeError, match="demo-only"):
        Settings.load(tmp_path)


def test_demo_order_mode_requires_explicit_opt_in(monkeypatch, tmp_path):
    _set_demo_env(monkeypatch, tmp_path)
    monkeypatch.setenv("BOT_MODE", "demo_order")
    with pytest.raises(RuntimeError, match="ALLOW_DEMO_ORDERS=true"):
        Settings.load(tmp_path)
```

- [ ] **Step 2: Run the focused tests to verify failure**

Run: `uv run pytest tests/test_config.py -q`

Expected: FAIL because `Settings.load()` currently permits `prod` and has no `BOT_MODE` gate.

- [ ] **Step 3: Implement demo-only settings and mode parsing**

```python
DEMO_BASE_URL = "https://external-api.demo.kalshi.co"
RunMode = Literal["collector", "demo_order"]

@dataclass(frozen=True)
class Settings:
    env: Literal["demo"]
    base_url: str
    prefix: str
    key_id: str
    private_key_path: Path
    home: Path
    mode: RunMode
    limits: Limits

    @classmethod
    def load(cls, home: Path | None = None) -> "Settings":
        # load .env first
        if os.environ.get("KALSHI_ENV", "demo") != "demo":
            raise RuntimeError("This rebuild is demo-only; KALSHI_ENV must be 'demo'")
        mode = os.environ.get("BOT_MODE", "collector")
        if mode not in {"collector", "demo_order"}:
            raise RuntimeError("BOT_MODE must be 'collector' or 'demo_order'")
        if mode == "demo_order" and os.environ.get("ALLOW_DEMO_ORDERS") != "true":
            raise RuntimeError("demo_order requires ALLOW_DEMO_ORDERS=true")
        return cls(
            env="demo", base_url=DEMO_BASE_URL, prefix=PREFIX,
            key_id=os.environ["KALSHI_API_KEY_ID"],
            private_key_path=Path(os.environ["KALSHI_PRIVATE_KEY_PATH"]),
            home=home, mode=mode, limits=Limits(),
        )

    def require_demo_write(self) -> None:
        if self.env != "demo" or self.base_url != DEMO_BASE_URL:
            raise RuntimeError("Refusing write outside approved Kalshi demo endpoint")
```

Remove `--env prod` parsing from `run.py`; accept `--mode collector|demo_order` only and let `Settings.load()` enforce the environment. Update `.env.example` to use `BOT_MODE=collector`, leave `ALLOW_DEMO_ORDERS` commented, and retain no production URL/key instructions. The launchd plist must pass `--mode collector`.

- [ ] **Step 4: Run focused tests**

Run: `uv run pytest tests/test_config.py tests/test_run.py -q`

Expected: PASS with no code path that accepts `prod`.

- [ ] **Step 5: Commit**

```bash
git add src/kalshi_bot/config.py src/kalshi_bot/run.py .env.example \
  scripts/com.michael.kalshibot.plist tests/test_config.py tests/test_run.py
git commit -m "feat: enforce demo-only bot configuration"
```

### Task 2: Add normalized fixed-point exchange records

**Files:**
- Create: `src/kalshi_bot/domain.py`
- Test: `tests/test_domain.py`

**Interfaces:**
- Produces: `dollars_to_microcents(value: str | Decimal | int) -> int`
- Produces: `fp_to_hundredths(value: str | Decimal | int) -> int`
- Produces: frozen `MarketPosition`, `ExchangeOrder`, `ExchangeFill`, `ExchangeSettlement`, `PortfolioState` dataclasses.
- Consumed by: `kalshi_client.py`, `portfolio.py`, `reconcile.py`, `journal.py`.

- [ ] **Step 1: Write the failing normalization and parse tests**

```python
def test_dollars_to_microcents_preserves_six_decimal_places():
    assert dollars_to_microcents("29.500000") == 2_950_000
    assert dollars_to_microcents("0.000001") == 1


def test_market_position_reads_current_v2_payload():
    p = MarketPosition.from_api({
        "ticker": "KXHIGHNY-26JUL10-T87",
        "position_fp": "-50.00",
        "market_exposure_dollars": "29.500000",
        "realized_pnl_dollars": "0.000000",
        "fees_paid_dollars": "0.000000",
    })
    assert p.signed_contract_hundredths == -5_000
    assert p.market_exposure_microcents == 2_950_000
```

- [ ] **Step 2: Run the focused test to verify failure**

Run: `uv run pytest tests/test_domain.py -q`

Expected: FAIL because `domain.py` does not exist.

- [ ] **Step 3: Implement immutable records without float conversion**

```python
MICROCENTS_PER_DOLLAR = 1_000_000
HUNDREDTHS_PER_CONTRACT = 100

def dollars_to_microcents(value: str | Decimal | int) -> int:
    return int((Decimal(str(value)) * MICROCENTS_PER_DOLLAR).to_integral_exact())

@dataclass(frozen=True)
class MarketPosition:
    ticker: str
    signed_contract_hundredths: int
    market_exposure_microcents: int
    realized_pnl_microcents: int
    fees_paid_microcents: int

    @classmethod
    def from_api(cls, raw: Mapping[str, Any]) -> "MarketPosition":
        return cls(
            ticker=str(raw["ticker"]),
            signed_contract_hundredths=fp_to_hundredths(raw["position_fp"]),
            market_exposure_microcents=dollars_to_microcents(raw["market_exposure_dollars"]),
            realized_pnl_microcents=dollars_to_microcents(raw["realized_pnl_dollars"]),
            fees_paid_microcents=dollars_to_microcents(raw["fees_paid_dollars"]),
        )
```

Implement equivalent `from_api` constructors for order/fill/settlement records. Validate required keys and raise `ValueError` with the missing field name; do not silently substitute legacy integer fields.

- [ ] **Step 4: Run focused tests**

Run: `uv run pytest tests/test_domain.py -q`

Expected: PASS, including negative positions and six-decimal values.

- [ ] **Step 5: Commit**

```bash
git add src/kalshi_bot/domain.py tests/test_domain.py
git commit -m "feat: normalize Kalshi V2 fixed-point records"
```

### Task 3: Extend the Kalshi client for exchange truth and safe writes

**Files:**
- Modify: `src/kalshi_bot/kalshi_client.py:1-113`
- Modify: `tests/test_kalshi_client.py`

**Interfaces:**
- Produces: `get_portfolio_state() -> PortfolioState`
- Produces: `get_order(order_id: str) -> ExchangeOrder`
- Produces: `get_fills() -> list[ExchangeFill]`
- Produces: `get_settlements() -> list[ExchangeSettlement]`
- Produces: `get_orderbook(ticker: str, depth: int = 1) -> dict[str, list[tuple[int, int]]]`
- Produces: `create_passive_order(intent: EconomicIntent, ticker: str, count_hundredths: int, limit_price_microcents: int, client_order_id: str, reduce_only: bool) -> ExchangeOrder`
- Consumed by: `reconcile.py`, `portfolio.py`, `executor.py`.

- [ ] **Step 1: Write failing client contract tests**

```python
def test_get_portfolio_state_uses_balance_and_current_v2_positions(session, client):
    session.request.side_effect = [json_response({"balance": 95_347, "portfolio_value": 2_133}),
                                   json_response({"market_positions": [CURRENT_POSITION]})]
    state = client.get_portfolio_state()
    assert state.available_balance_microcents == 953_470_000
    assert state.reported_position_value_microcents == 21_330_000
    assert state.positions[0].signed_contract_hundredths == -5_000


def test_create_passive_order_refuses_non_demo_client(client):
    client.base_url = "https://api.elections.kalshi.com"
    with pytest.raises(RuntimeError, match="demo"):
        client.create_passive_order(
            intent="buy_yes", ticker="KXHIGHNY-26JUL11-T88",
            count_hundredths=100, limit_price_microcents=500_000,
            client_order_id="test-order", reduce_only=False,
        )
```

- [ ] **Step 2: Run focused tests to verify failure**

Run: `uv run pytest tests/test_kalshi_client.py -q`

Expected: FAIL because the client returns legacy primitives and has no safe passive order method.

- [ ] **Step 3: Implement V2 reads and passive write shape**

Use the following write body exactly after `require_demo_write()` succeeds:

```python
body = {
    "ticker": ticker,
    "client_order_id": client_order_id,
    "side": book_side,
    "count": f"{count_hundredths / 100:.2f}",
    "price": f"{yes_price_microcents / 1_000_000:.4f}",
    "time_in_force": "good_till_canceled",
    "post_only": True,
    "cancel_order_on_pause": True,
    "reduce_only": reduce_only,
    "self_trade_prevention_type": "taker_at_cross",
}
```

Add explicit request helpers for `/portfolio/fills`, `/portfolio/settlements`, `/portfolio/orders/{order_id}`, and `/markets/{ticker}/orderbook`. Parse each response through Task 2 records. Keep generic `_request()` behavior unchanged for GETs, but route every POST/DELETE through a `_require_demo_write()` guard.

- [ ] **Step 4: Run focused tests**

Run: `uv run pytest tests/test_kalshi_client.py tests/test_domain.py -q`

Expected: PASS; tests must assert `post_only`, `cancel_order_on_pause`, and `reduce_only` are present in the order JSON.

- [ ] **Step 5: Commit**

```bash
git add src/kalshi_bot/kalshi_client.py tests/test_kalshi_client.py
git commit -m "feat: reconcile Kalshi V2 portfolio lifecycle"
```

### Task 4: Persist idempotent reconciliation data and calculate conservative marks

**Files:**
- Modify: `src/kalshi_bot/journal.py:1-145`
- Create: `src/kalshi_bot/portfolio.py`
- Create: `src/kalshi_bot/reconcile.py`
- Create: `tests/test_portfolio.py`
- Create: `tests/test_reconcile.py`
- Modify: `tests/test_journal.py`

**Interfaces:**
- Produces: `Journal.upsert_exchange_order(order: ExchangeOrder) -> None`
- Produces: `Journal.upsert_fill(fill: ExchangeFill) -> None`
- Produces: `Journal.upsert_settlement(settlement: ExchangeSettlement) -> None`
- Produces: `Journal.record_portfolio_snapshot(snapshot: CalculatedSnapshot) -> int`
- Produces: `mark_position(position: MarketPosition, book: OrderBook) -> int`
- Produces: `reconcile(client: KalshiClient, journal: Journal) -> CalculatedSnapshot`
- Consumed by: `run.py`, `report.py`, `risk.py`.

- [ ] **Step 1: Write failing reconciliation tests**

```python
def test_negative_yes_position_marks_at_yes_ask_as_a_liability():
    position = MarketPosition("T", -5_000, 29_500_000, 0, 0)
    book = OrderBook(ticker="T", yes_bids=((2_0000, 10_000),), yes_asks=((98_0000, 10_000),))
    assert mark_position(position, book) == -49_000_000


def test_reconcile_is_idempotent_for_same_fill_and_settlement(tmp_path, client):
    journal = Journal(tmp_path / "journal.db")
    client.get_fills.return_value = [FILL]
    client.get_settlements.return_value = [SETTLEMENT]
    reconcile(client, journal)
    reconcile(client, journal)
    assert journal.count_rows("fills") == 1
    assert journal.count_rows("settlements") == 1
```

- [ ] **Step 2: Run focused tests to verify failure**

Run: `uv run pytest tests/test_portfolio.py tests/test_reconcile.py -q`

Expected: FAIL because no reconciliation or marked-value modules exist.

- [ ] **Step 3: Add additive schema and conservative marking**

Add tables with `UNIQUE(order_id)`, `UNIQUE(fill_id)`, and `UNIQUE(ticker, settled_time)` constraints. Do not mutate or reinterpret existing `decisions`, `orders`, or `snapshots` rows.

```python
def mark_position(position: MarketPosition, book: OrderBook) -> int:
    qty = abs(position.signed_contract_hundredths)
    if position.signed_contract_hundredths > 0:
        if not book.yes_bids:
            return 0
        return book.yes_bids[0].price_microcents * qty // 100
    if position.signed_contract_hundredths < 0:
        if not book.yes_asks:
            return -(qty * 1_000_000 // 100)
        return -(book.yes_asks[0].price_microcents * qty // 100)
    return 0
```

`reconcile()` must fetch all positions, each position's top-of-book, tracked/current orders, fills, and settlements before storing a snapshot. Account equity is `available_balance + sum(conservative marks) - open_order_reserve`. Store the exchange-reported portfolio-value field without using it in the calculation.

- [ ] **Step 4: Run focused tests**

Run: `uv run pytest tests/test_journal.py tests/test_portfolio.py tests/test_reconcile.py -q`

Expected: PASS, including idempotence and both positive/negative position marks.

- [ ] **Step 5: Commit**

```bash
git add src/kalshi_bot/journal.py src/kalshi_bot/portfolio.py src/kalshi_bot/reconcile.py \
  tests/test_journal.py tests/test_portfolio.py tests/test_reconcile.py
git commit -m "feat: reconcile and conservatively mark demo portfolio"
```

### Task 5: Replace the weather scanner with rule and target-date validation

**Files:**
- Modify: `src/kalshi_bot/weather.py:1-58`
- Modify: `src/kalshi_bot/scanner.py:1-132`
- Create: `tests/test_weather_rules.py`
- Modify: `tests/test_weather.py`
- Modify: `tests/test_scanner.py`
- Modify: `tests/test_scanner_dollar_fields.py`

**Interfaces:**
- Produces: `ResolvedWeatherMarket.from_market(raw: Mapping[str, Any]) -> ResolvedWeatherMarket`
- Produces: `get_target_day_forecast(resolved: ResolvedWeatherMarket, session) -> ForecastSnapshot`
- Produces: `scan_weather(client, session, now) -> list[WeatherCandidate]`
- Consumed by: `run.py`, `evaluation.py`, `journal.py`.

- [ ] **Step 1: Write failing rule and target-day tests**

```python
def test_chicago_rule_requires_midway_mapping():
    market = {"ticker": "KXHIGHCHI-26JUL11-T88", "rules_primary": MIDWAY_RULE,
              "cap_strike": 88, "close_time": "2026-07-12T05:59:00Z"}
    resolved = ResolvedWeatherMarket.from_market(market)
    assert resolved.station == "KMDW"
    assert resolved.target_date == date(2026, 7, 11)


def test_unknown_denver_source_is_untradeable():
    with pytest.raises(ValueError, match="unverified resolution station"):
        ResolvedWeatherMarket.from_market(DENVER_RULE_WITHOUT_STATION)


def test_hourly_forecast_selects_contract_local_date(not_today_response):
    resolved = resolved_for("KXHIGHNY-26JUL11-T88", "Central Park")
    snapshot = get_target_day_forecast(resolved, not_today_response)
    assert snapshot.target_date == date(2026, 7, 11)
    assert snapshot.high_fahrenheit == 88
```

- [ ] **Step 2: Run focused tests to verify failure**

Run: `uv run pytest tests/test_weather_rules.py tests/test_weather.py tests/test_scanner.py -q`

Expected: FAIL because the current scanner uses coordinates by series and returns the first daytime period.

- [ ] **Step 3: Implement allowlisted rules and timezone-aware hourly selection**

Define four allowlist entries with exact rule phrases, station IDs, coordinates, and IANA zones:

```python
WEATHER_RULES = {
    "KXHIGHNY": StationRule("Central Park, New York", "KNYC", 40.7831, -73.9712, "America/New_York"),
    "KXHIGHCHI": StationRule("Chicago Midway", "KMDW", 41.78598, -87.75242, "America/Chicago"),
    "KXHIGHMIA": StationRule("Miami International Airport", "KMIA", 25.7959, -80.2870, "America/New_York"),
    "KXHIGHAUS": StationRule("Austin Bergstrom", "KAUS", 30.1975, -97.6664, "America/Chicago"),
}
```

Parse `event_ticker`/ticker dates with `datetime.strptime("26JUL11", "%y%b%d")`. Fetch `forecastHourly` from the NWS point response, parse each `startTime` with `datetime.fromisoformat`, convert it into the resolved IANA zone, and use the maximum temperature among timestamps whose local date equals the contract date. Save the source URLs and issue time. Return no candidate for unavailable dates, malformed rules, unknown series, forecast older than six hours, missing bid/ask, or close time within twelve hours.

- [ ] **Step 4: Run focused tests**

Run: `uv run pytest tests/test_weather_rules.py tests/test_weather.py tests/test_scanner.py tests/test_scanner_dollar_fields.py -q`

Expected: PASS; update the existing expired fixture to use a future close relative to its injected clock rather than wall-clock time.

- [ ] **Step 5: Commit**

```bash
git add src/kalshi_bot/weather.py src/kalshi_bot/scanner.py tests/test_weather_rules.py \
  tests/test_weather.py tests/test_scanner.py tests/test_scanner_dollar_fields.py
git commit -m "feat: align weather candidates with contract rules"
```

### Task 6: Implement collector records, calibration metrics, and eligibility gates

**Files:**
- Create: `src/kalshi_bot/evaluation.py`
- Modify: `src/kalshi_bot/journal.py`
- Create: `tests/test_evaluation.py`
- Modify: `tests/test_journal.py`

**Interfaces:**
- Produces: `WeatherObservation`, `CandidateEvaluation`, `EligibilityResult`
- Produces: `probability_from_empirical_errors(forecast_high: int, strike: Strike, training: Sequence[WeatherObservation]) -> Decimal`
- Produces: `expected_calibration_error(observations, bins=5) -> Decimal`
- Produces: `brier_score(observations) -> Decimal`
- Produces: `evaluate_candidate(candidate, history, book, now) -> EligibilityResult`
- Consumed by: `run.py`, `executor.py`, `report.py`.

- [ ] **Step 1: Write failing metric and gate tests**

```python
def test_collector_gate_requires_100_resolved_observations():
    result = evaluate_candidate(CANDIDATE, history=make_history(99), book=DEEP_BOOK, now=NOW)
    assert result.allowed is False
    assert result.reason == "insufficient calibration observations: 99 < 100"


def test_empirical_error_model_uses_only_training_observations():
    training = [observation(forecast_high=80, final_high=81) for _ in range(80)]
    probability = probability_from_empirical_errors(80, GreaterThan(80), training)
    assert probability == Decimal("81") / Decimal("82")


def test_gate_rejects_edge_that_does_not_clear_two_ticks_and_fees():
    result = evaluate_candidate(CANDIDATE_WITH_ONE_CENT_EDGE, make_history(100), DEEP_BOOK, NOW)
    assert result.allowed is False
    assert result.reason == "net edge does not clear fees and two-tick reserve"


def test_expected_calibration_error_uses_five_equal_width_bins():
    assert expected_calibration_error(CALIBRATED_OBSERVATIONS, bins=5) == Decimal("0")
```

- [ ] **Step 2: Run focused tests to verify failure**

Run: `uv run pytest tests/test_evaluation.py -q`

Expected: FAIL because no collector/evaluation module exists.

- [ ] **Step 3: Implement deterministic evaluation**

Persist every `WeatherObservation` with station, target date, forecast issue timestamp, forecast high, model probability, candidate ticker, rule text hash, final reported high, and final YES outcome. Persist every candidate decision with the exact book levels and one rejection/deferral reason. Until a station/lead group has 100 resolved observations, collector candidates store `model_probability=None` and do not calculate an edge.

For an eligible group, fit a discrete empirical error distribution only on the earliest 80 percent of observations ordered by forecast issue time. `probability_from_empirical_errors()` returns the Laplace-smoothed fraction of training errors whose forecast-plus-error satisfies the contract strike. Evaluate calibration and Brier score only on the latest 20 percent of observations. This temporal split prevents the model from approving itself on the examples used to fit its error distribution.

```python
def evaluate_candidate(candidate: WeatherCandidate, history: Sequence[WeatherObservation],
                       book: OrderBook, now: datetime) -> EligibilityResult:
    if len(history) < 100:
        return EligibilityResult(False, "insufficient calibration observations: "
                                 f"{len(history)} < 100")
    training, holdout = split_by_issue_time(history, training_fraction=Decimal("0.80"))
    if expected_calibration_error(holdout, bins=5) > Decimal("0.05"):
        return EligibilityResult(False, "five-bin calibration error exceeds 0.05")
    if brier_score(holdout) >= climatology_brier_score(training, holdout):
        return EligibilityResult(False, "Brier score does not beat climatology baseline")
    if candidate.close_time - now < timedelta(hours=12):
        return EligibilityResult(False, "market is within twelve-hour close cutoff")
    if now - candidate.forecast.issued_at > timedelta(hours=6):
        return EligibilityResult(False, "forecast is older than six hours")
    # calculate limit-price EV minus exact fee and 2 * tick size
    return EligibilityResult(False, "collector mode")
```

The function returns `collector mode` whenever configuration is collector, even if all statistical conditions pass. It may return `allowed=True` only when mode is `demo_order`, depth contains one whole contract at the passive price, and the net-edge test passes.

- [ ] **Step 4: Run focused tests**

Run: `uv run pytest tests/test_evaluation.py tests/test_journal.py -q`

Expected: PASS, including 99/100 boundary, calibration/Brier failures, stale forecasts, close cutoff, fee reserve, and collector-mode refusal.

- [ ] **Step 5: Commit**

```bash
git add src/kalshi_bot/evaluation.py src/kalshi_bot/journal.py \
  tests/test_evaluation.py tests/test_journal.py
git commit -m "feat: collect weather calibration and gate demo orders"
```

### Task 7: Rebuild risk and execution around signed economic intent

**Files:**
- Modify: `src/kalshi_bot/risk.py:1-85`
- Modify: `src/kalshi_bot/executor.py:1-48`
- Modify: `tests/test_risk.py`
- Modify: `tests/test_executor.py`

**Interfaces:**
- Produces: `EconomicIntent = Literal["buy_yes", "buy_no", "reduce_yes", "reduce_no"]`
- Produces: `RiskEngine.check(intent, ticker, count_hundredths, limit_price, snapshot) -> tuple[bool, str]`
- Produces: `execute_demo_order(evaluation, snapshot, client, journal) -> ExchangeOrder | None`
- Consumed by: `run.py`.

- [ ] **Step 1: Write failing risk and execution tests**

```python
def test_buy_no_counts_as_exposure_even_though_v2_instruction_is_an_ask(tmp_path):
    risk = make_risk(tmp_path)
    ok, reason = risk.check(intent="buy_no", ticker="T", count_hundredths=10_000,
                            limit_price_microcents=600_000, snapshot=near_market_cap_snapshot())
    assert not ok and "per-market cap" in reason


def test_reduce_yes_requires_existing_long_inventory(tmp_path):
    ok, reason = make_risk(tmp_path).check("reduce_yes", "T", 100, 500_000, empty_snapshot())
    assert not ok and reason == "cannot reduce YES without sufficient long YES inventory"


def test_collector_mode_never_calls_create_order(tmp_path):
    execute_demo_order(collector_evaluation(), SNAPSHOT, client=MagicMock(), journal=Journal(tmp_path / "j.db"))
    client.create_passive_order.assert_not_called()
```

- [ ] **Step 2: Run focused tests to verify failure**

Run: `uv run pytest tests/test_risk.py tests/test_executor.py -q`

Expected: FAIL because current tests pass free-form `buy`/`sell` dicts and all `sell` actions bypass caps.

- [ ] **Step 3: Implement signed exposure checks and one-order execution**

Map economic intent to signed YES delta: `buy_yes=+count`, `buy_no=-count`, `reduce_yes=-count`, `reduce_no=+count`. Reductions validate that applying the delta moves the current signed position toward zero and never through zero. Increases use worst-case collateral (`price` for YES, `1-price` for NO) plus exact fee and count against per-market/total caps.

`execute_demo_order()` must return without writing unless `EligibilityResult.allowed` is true, settings mode is `demo_order`, and no tracked/resting order exists for the ticker. It submits exactly one `post_only` one-contract order through Task 3. It records `submitted`, never `placed` or `filled`.

- [ ] **Step 4: Run focused tests**

Run: `uv run pytest tests/test_risk.py tests/test_executor.py -q`

Expected: PASS, including negative YES/long NO, naked-reduction rejection, duplicate prevention, and no writes in collector mode.

- [ ] **Step 5: Commit**

```bash
git add src/kalshi_bot/risk.py src/kalshi_bot/executor.py tests/test_risk.py tests/test_executor.py
git commit -m "feat: enforce signed demo exposure and collector execution"
```

### Task 8: Orchestrate reconciliation-first collection and truthful reports

**Files:**
- Modify: `src/kalshi_bot/run.py:1-103`
- Modify: `src/kalshi_bot/report.py:1-54`
- Modify: `tests/test_run.py`
- Modify: `tests/test_report.py`
- Modify: `README.md:1-78`
- Modify: `scripts/smoke_demo.py:1-33`

**Interfaces:**
- Produces: `run_once(settings: Settings) -> int`
- Produces: `daily_report(journal: Journal, date_utc: str) -> str`
- Consumes: Tasks 3-7 interfaces in this order: reconcile, scan, evaluate, optionally execute, reconcile again, report.

- [ ] **Step 1: Write failing orchestration and report tests**

```python
def test_collector_run_reconciles_and_records_candidates_without_an_order(monkeypatch, tmp_path):
    settings = collector_settings(tmp_path)
    monkeypatch.setattr(run_mod, "reconcile", lambda *_: SNAPSHOT)
    monkeypatch.setattr(run_mod, "scan_weather", lambda *_: [CANDIDATE])
    monkeypatch.setattr(run_mod, "evaluate_candidate", lambda *_: collector_evaluation())
    assert run_mod.run_once(settings) == 0
    assert Journal(settings.db_path).candidate_count() == 1


def test_daily_report_separates_cash_marks_reserve_and_settled_pnl(tmp_path):
    report = daily_report(seed_reconciled_journal(tmp_path), "2026-07-10")
    assert "Available cash:" in report
    assert "Conservative open-position value:" in report
    assert "Settled net P&L:" in report
    assert "submitted" in report
```

- [ ] **Step 2: Run focused tests to verify failure**

Run: `uv run pytest tests/test_run.py tests/test_report.py -q`

Expected: FAIL because the current run calls the LLM and the report uses old snapshots/decision states.

- [ ] **Step 3: Implement the reconciliation-first run**

Replace `make_decider_client`, `build_prompt`, and `decide` calls with:

```python
snapshot = reconcile(client, journal)
candidates = scan_weather(client, session, now=utc_now())
for candidate in candidates:
    history = journal.observations_for(candidate.station, candidate.lead_bucket)
    evaluation = evaluate_candidate(candidate, history, candidate.orderbook, utc_now(), settings.mode)
    journal.record_candidate(candidate, evaluation)
    if evaluation.allowed:
        execute_demo_order(evaluation, snapshot, client, journal)
snapshot = reconcile(client, journal)
```

The `--report` command is read-only. The smoke script calls `get_portfolio_state()` and `reconcile()` then prints the demo endpoint, available cash, conservative marks, and count of current positions; it cannot call an order endpoint. The README names collector mode as the default and shows `BOT_MODE=demo_order` plus `ALLOW_DEMO_ORDERS=true` as a demo-only opt-in after gates pass.

- [ ] **Step 4: Run focused tests**

Run: `uv run pytest tests/test_run.py tests/test_report.py -q`

Expected: PASS; assert no import or call path reaches `decide.py`.

- [ ] **Step 5: Commit**

```bash
git add src/kalshi_bot/run.py src/kalshi_bot/report.py tests/test_run.py tests/test_report.py \
  README.md scripts/smoke_demo.py
git commit -m "feat: run deterministic demo weather collection"
```

### Task 9: Verify the complete demo-only story

**Files:**
- Modify: `README.md`
- Test: all `tests/`

**Interfaces:**
- Consumes: the complete rebuilt collector.
- Produces: evidence that configuration refuses production, collector mode does not write, and reports reflect exchange lifecycle.

- [ ] **Step 1: Add end-to-end test fixtures for a current V2 cycle**

```python
def test_demo_collector_cycle_records_current_v2_state_without_writes(tmp_path, monkeypatch):
    settings = collector_settings(tmp_path)
    client = fake_client_with_current_v2_position_order_fill_and_settlement()
    monkeypatch.setattr(run_mod, "make_client", lambda _: client)
    assert run_mod.run_once(settings) == 0
    assert client.create_passive_order.call_count == 0
    report = daily_report(Journal(settings.db_path), "2026-07-10")
    assert "Conservative open-position value:" in report
```

- [ ] **Step 2: Run it to verify it fails before fixture wiring**

Run: `uv run pytest tests/test_run.py::test_demo_collector_cycle_records_current_v2_state_without_writes -q`

Expected: FAIL until the full run/reconciliation/report seams are wired.

- [ ] **Step 3: Add the fixture wiring and user documentation**

Document the operational commands exactly:

```bash
uv run pytest
BOT_MODE=collector uv run python -m kalshi_bot.run
BOT_MODE=collector uv run python -m kalshi_bot.run --report
```

Document that demo orders require both `BOT_MODE=demo_order` and
`ALLOW_DEMO_ORDERS=true`, are still blocked by `HALT`, and are unavailable
until the data gates allow a one-contract candidate. State that this is an
experiment, not a profit guarantee.

- [ ] **Step 4: Run all automated verification**

Run: `uv run pytest -q && uv run python scripts/smoke_demo.py && BOT_MODE=collector uv run python -m kalshi_bot.run --report`

Expected: all tests pass; smoke/report commands identify the demo endpoint and create no orders.

- [ ] **Step 5: Commit**

```bash
git add README.md tests/test_run.py
git commit -m "test: verify demo-only weather collector workflow"
```

## Plan self-review

- **Spec coverage:** Tasks 1 and 7 enforce demo-only writes and signed economic exposure. Tasks 2-4 normalize and reconcile the current API. Task 5 enforces station/date/rule alignment. Task 6 establishes calibration and eligibility. Tasks 8-9 remove LLM execution, produce truthful reports, and verify the collector workflow.
- **Completeness scan:** Every code-changing task names concrete paths, interfaces, tests, commands, and acceptance results.
- **Type consistency:** Money uses integer microcents from `domain.py`; contract quantities use integer hundredths; `EconomicIntent` is the sole interface between evaluation, risk, and executor; `EligibilityResult` is the sole authorization to submit an order.
