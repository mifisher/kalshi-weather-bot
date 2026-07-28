# Kalshi Demo Weather Rebuild Design

## Purpose

Replace the current uncalibrated, LLM-directed demo trader with a demo-only
weather experiment that can accurately answer whether its strategy has a
fee-aware, executable edge. This is not a production-trading release and it
must never submit an order to a production Kalshi account.

## Evidence motivating the rebuild

The current bot cannot be evaluated safely or honestly:

- It reads removed integer `position` and `market_exposure` fields while the
  exchange returns `position_fp` and `market_exposure_dollars`, so snapshots
  record open positions as zero.
- It reports order submission as a placed trade and never reconciles exchange
  fills, partial fills, cancellations, or settlements.
- It chooses a forecast by taking the first daytime NWS period instead of the
  weather contract's dated local day.
- Its Chicago forecast coordinate is O'Hare although the contract rules name
  Chicago Midway.
- A `buy no` economic decision maps to a V2 ask and produces a negative YES
  position. That is valid exchange mechanics, but the current risk layer
  treats every sell as a risk-reducing exit.
- The current fixed three-degree normal distribution has no calibration or
  out-of-sample evidence.

## Chosen approach

Build a deterministic, demo-only weather experiment with three layers:

1. **Exchange truth layer.** Normalize Kalshi V2 fixed-point values with
   `Decimal`, preserve raw responses, reconcile the authoritative order,
   fill, position, and settlement lifecycle, and value holdings conservatively.
2. **Rule-aligned weather layer.** Trade only allowlisted daily-high series
   whose rules can be parsed into an exact weather station and local target
   date. Fetch the NWS forecast for that target date, never a generic first
   daytime period. A contract with an unknown station, date, or rule shape is
   untradeable.
3. **Evaluation and execution layer.** Generate deterministic candidates,
   but collect and evaluate them before allowing new demo orders. When
   execution is enabled, use passive, bounded orders, reconcile their actual
   fills, and cancel stale orders. No LLM selects trades or sizes positions.

This is preferable to continuing the existing strategy because it first makes
losses and profits measurable, then permits a weather edge only when it is
calibrated and survives actual costs. It deliberately does not attempt
five-minute crypto, macro-news, sports, or cross-exchange strategies.

## Demo-only invariant

- `KALSHI_ENV` must equal `demo` for every command that can submit or cancel
  an order. Any other value exits before constructing a write-capable client.
- The demo base URL must be an approved Kalshi demo endpoint. A configuration
  mismatch exits with a clear error.
- Production URLs, production credentials, and production scheduling are out
  of scope. There is no production override in this rebuild.
- `HALT` remains a hard kill switch. Collector and reporting commands may run
  with `HALT` present; order submission may not.

## Components and responsibilities

### Fixed-point and portfolio normalization

Create a focused normalization module for dollar strings and fractional
contract counts. It exposes immutable records for market positions, orders,
fills, settlements, and portfolio state. Monetary calculations use integer
microcents or `Decimal`; conversion to display cents happens only at report
boundaries.

`PortfolioSnapshot` stores:

- available balance from the exchange;
- independently calculated conservative liquidation value of every signed
  position using the current executable side of the order book;
- exchange-reported `portfolio_value` as an audit field, not as an unverified
  substitute for the independent calculation;
- open-order reserve and an explicit calculated account-equity value.

Negative YES positions are modeled as NO exposure, including their maximum
loss and close cost. Economic intent (`buy_yes`, `buy_no`, `reduce_yes`,
`reduce_no`) remains distinct from the V2 book instruction (`bid` or `ask`).

### Reconciliation

Each scheduled cycle first fetches current positions, tracked orders, fills,
and settlements. It records idempotent raw snapshots and lifecycle changes:

`proposed -> submitted -> resting | partially_filled | executed | canceled |
rejected`, followed by settlement where applicable.

A submitted order is never reported as filled. P&L reports are calculated
from reconciled fills and settlements, with open positions separately marked
to conservative liquidation value. The report must show available cash, open
position value, open-order reserve, realized P&L, unrealized liquidation P&L,
and settled net P&L after fees.

### Rule-aligned weather candidates

The scanner first reads each market's `rules_primary`, strike fields,
`event_ticker`, and close time. It accepts only daily-high markets with a
known mapping:

| Series | Rule location | Forecast station |
|---|---|---|
| KXHIGHNY | Central Park | Central Park only |
| KXHIGHCHI | Chicago Midway | Midway only |
| KXHIGHMIA | Miami International Airport | Miami International only |
| KXHIGHAUS | Austin Bergstrom | Austin Bergstrom only |

Denver stays collector-only until its exact resolution station is verified
from the market rule and source document. The source mapping must be derived
from the rule text and checked against the allowlist; a ticker alone is never
sufficient.

The weather client requests NWS point and hourly forecast data, converts each
hour to the market's local timezone, and derives the target day's forecast
distribution. It persists the forecast issue time, target date, source URLs,
and the observed final NWS Daily Climate Report outcome. It does not trade
within twelve hours of close and rejects stale forecast snapshots.

### Model and eligibility

The first release records a deterministic probability distribution but runs
in collector mode by default. It does not infer an edge from an LLM or use
macro watch lists. Calibration is grouped by station and forecast lead time.

An opportunity may become order-eligible only when all conditions hold:

- at least 100 resolved, rule-aligned forecast observations exist in its
  calibration group;
- its five-bin expected calibration error is at most 0.05 and its Brier score
  is lower than the same group's climatology baseline;
- expected value, computed at the proposed limit price, clears exchange fees,
  the executable spread, and a two-tick reserve;
- book depth can support the proposed size without crossing the limit price;
- the market is at least twelve hours from close, its forecast is less than
  six hours old, and its order is not stale;
- the resulting signed market and total portfolio exposures remain inside the
  hard caps.

The initial size is one contract per eligible opportunity. Any later size
increase requires 100 settled eligible demo trades, positive net settled P&L
after fees, and a positive lower 95% bootstrap confidence bound on per-trade
net P&L. These gates are recorded in the report and are not LLM-overridable.

### Risk and order execution

Risk works on signed economic exposure, not request verbs. A requested
reduction is accepted only when the current signed position has enough
inventory; otherwise it is rejected. An exposure-increasing NO position is
subject to the same per-market and total caps as an exposure-increasing YES
position.

Orders are limit-only, post-only, and include an exchange pause-cancel
instruction. The executor creates at most one order per ticker per cycle,
does not duplicate a resting order, and cancels an order when its forecast is
superseded, it becomes stale, or it approaches the close cutoff.

## Data flow

1. Reconcile portfolio and tracked lifecycle records from the demo API.
2. Capture market rules, order book, NWS forecast snapshot, and candidate
   probability for each eligible series.
3. Store candidates and evaluation facts even when no order is allowed.
4. Apply deterministic eligibility and risk checks.
5. In collector mode, journal the rejected or deferred reason. In enabled
   demo-order mode, submit one passive order and journal the exchange order ID.
6. On future cycles, reconcile fills and settlements, calculate net P&L, and
   update calibration metrics.
7. Generate a daily report from reconciled data only.

## Failure behavior

- Missing/ambiguous rule, station, forecast target date, order book, or source
  data means no order for that market.
- Exchange/API failures do not fall back to stale data. They journal an error
  and leave existing orders unchanged unless a cancellation is explicitly
  confirmed.
- A reconciliation mismatch, impossible lifecycle transition, or negative
  unreserved collateral triggers the kill switch and prevents future writes.
- A model-gate failure means collector mode, not a looser threshold.

## Verification

The implementation will be test-driven and must cover:

- current Kalshi V2 dollar/fixed-point payloads and the historical legacy
  fixture;
- long YES, long NO, reductions, and rejected naked reductions;
- conservative liquidation calculations for positive and negative positions;
- full, partial, resting, canceled, and settled order lifecycles;
- exact city/station/date extraction and rejection of unverified Denver rules;
- target-date forecast selection across local-time day boundaries;
- eligibility gates, fees, spread, depth, stale-order cancellation, duplicate
  prevention, and demo-only refusal;
- report totals reconciled to fills, settlements, and open marked positions.

`uv run pytest` and a demo-only read/smoke check must pass. No command in the
verification suite may create a production order.

## Deferred work

Production deployment, capital funding, VPS scheduling, cross-exchange
arbitrage, five-minute crypto, LLM trade selection, and a claim of
profitability are explicitly deferred. A production design starts only after
the demo gate above is met and the user separately authorizes a funded
production account.
