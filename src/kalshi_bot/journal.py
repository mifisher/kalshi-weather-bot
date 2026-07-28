"""Audit journal: every decision, order, and equity snapshot lands in SQLite.

This is both the risk engine's memory (day-start equity, peak equity, halt
flags) and the raw data for daily reports / the trading-journal dataset.
"""

import json
import sqlite3
from datetime import date, datetime, timezone
from decimal import Decimal
from pathlib import Path

from .domain import ExchangeFill, ExchangeOrder, ExchangeSettlement
from .portfolio import CalculatedSnapshot

SCHEMA = """
CREATE TABLE IF NOT EXISTS decisions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ts TEXT NOT NULL,
    run_id TEXT NOT NULL,
    ticker TEXT NOT NULL,
    action TEXT NOT NULL,
    side TEXT NOT NULL,
    price_cents INTEGER NOT NULL,
    count INTEGER NOT NULL,
    confidence REAL,
    thesis TEXT,
    status TEXT NOT NULL,          -- proposed | rejected | placed | dry_run | error
    reject_reason TEXT
);
CREATE TABLE IF NOT EXISTS orders (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ts TEXT NOT NULL,
    order_id TEXT,
    decision_id INTEGER,
    ticker TEXT NOT NULL,
    action TEXT NOT NULL,
    side TEXT NOT NULL,
    price_cents INTEGER NOT NULL,
    count INTEGER NOT NULL,
    status TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS snapshots (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ts TEXT NOT NULL,
    balance_cents INTEGER NOT NULL,
    positions_value_cents INTEGER NOT NULL,
    equity_cents INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS flags (
    name TEXT PRIMARY KEY,
    value TEXT
);
CREATE TABLE IF NOT EXISTS runs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ts TEXT NOT NULL,
    run_id TEXT NOT NULL,
    summary TEXT
);
CREATE TABLE IF NOT EXISTS exchange_orders (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    order_id TEXT NOT NULL UNIQUE,
    client_order_id TEXT NOT NULL,
    ticker TEXT NOT NULL,
    side TEXT NOT NULL,
    action TEXT NOT NULL,
    book_side TEXT NOT NULL,
    status TEXT NOT NULL,
    yes_price_microcents INTEGER NOT NULL,
    no_price_microcents INTEGER NOT NULL,
    filled_count_hundredths INTEGER NOT NULL,
    remaining_count_hundredths INTEGER NOT NULL,
    initial_count_hundredths INTEGER NOT NULL,
    taker_fill_cost_microcents INTEGER NOT NULL,
    maker_fill_cost_microcents INTEGER NOT NULL,
    taker_fees_microcents INTEGER NOT NULL,
    maker_fees_microcents INTEGER NOT NULL,
    created_time TEXT NOT NULL,
    last_update_time TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS fills (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    fill_id TEXT NOT NULL UNIQUE,
    order_id TEXT NOT NULL,
    ticker TEXT NOT NULL,
    side TEXT NOT NULL,
    action TEXT NOT NULL,
    book_side TEXT NOT NULL,
    count_hundredths INTEGER NOT NULL,
    yes_price_microcents INTEGER NOT NULL,
    no_price_microcents INTEGER NOT NULL,
    is_taker INTEGER NOT NULL,
    fee_microcents INTEGER NOT NULL,
    created_time TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS settlements (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ticker TEXT NOT NULL,
    market_result TEXT NOT NULL,
    yes_count_hundredths INTEGER NOT NULL,
    yes_total_cost_microcents INTEGER NOT NULL,
    no_count_hundredths INTEGER NOT NULL,
    no_total_cost_microcents INTEGER NOT NULL,
    revenue_microcents INTEGER NOT NULL,
    fee_microcents INTEGER NOT NULL,
    settlement_value_microcents INTEGER NOT NULL,
    settled_time TEXT NOT NULL,
    UNIQUE(ticker, settled_time)
);
CREATE TABLE IF NOT EXISTS portfolio_snapshots (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ts TEXT NOT NULL,
    available_balance_microcents INTEGER NOT NULL,
    conservative_position_value_microcents INTEGER NOT NULL,
    reported_position_value_microcents INTEGER NOT NULL,
    open_order_reserve_microcents INTEGER NOT NULL,
    account_equity_microcents INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS weather_observations (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    station TEXT NOT NULL,
    target_date TEXT NOT NULL,
    forecast_issued_at TEXT NOT NULL,
    forecast_high INTEGER NOT NULL,
    model_probability TEXT,
    candidate_ticker TEXT NOT NULL,
    rule_text_hash TEXT NOT NULL,
    strike_description TEXT NOT NULL,
    final_reported_high INTEGER,
    final_yes_outcome INTEGER
);
CREATE TABLE IF NOT EXISTS candidate_evaluations (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ts TEXT NOT NULL,
    candidate_ticker TEXT NOT NULL,
    station TEXT NOT NULL,
    target_date TEXT NOT NULL,
    model_probability TEXT,
    side TEXT,
    passive_price_microcents INTEGER,
    net_edge_microcents INTEGER,
    yes_bids TEXT NOT NULL,
    yes_asks TEXT NOT NULL,
    allowed INTEGER NOT NULL,
    reason TEXT NOT NULL
);
CREATE UNIQUE INDEX IF NOT EXISTS weather_observation_sample
    ON weather_observations(station, target_date, forecast_issued_at);
"""


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


class Journal:
    def __init__(self, db_path: Path | str):
        self.conn = sqlite3.connect(str(db_path))
        self.conn.row_factory = sqlite3.Row
        self.conn.execute("PRAGMA journal_mode=WAL")
        self.conn.executescript(SCHEMA)
        self.conn.commit()

    # -- decisions / orders ---------------------------------------------
    def record_decision(self, run_id: str, d: dict, status: str,
                        reject_reason: str | None = None) -> int:
        cur = self.conn.execute(
            "INSERT INTO decisions (ts, run_id, ticker, action, side, price_cents,"
            " count, confidence, thesis, status, reject_reason)"
            " VALUES (?,?,?,?,?,?,?,?,?,?,?)",
            (_now(), run_id, d["ticker"], d["action"], d["side"], d["price_cents"],
             d["count"], d.get("confidence"), d.get("thesis"), status, reject_reason))
        self.conn.commit()
        return cur.lastrowid

    def record_order(self, decision_id: int, order: dict, d: dict, status: str) -> int:
        cur = self.conn.execute(
            "INSERT INTO orders (ts, order_id, decision_id, ticker, action, side,"
            " price_cents, count, status) VALUES (?,?,?,?,?,?,?,?,?)",
            (_now(), order.get("order_id"), decision_id, d["ticker"], d["action"],
             d["side"], d["price_cents"], d["count"], status))
        self.conn.commit()
        return cur.lastrowid

    def record_run(self, run_id: str, summary: str) -> None:
        self.conn.execute("INSERT INTO runs (ts, run_id, summary) VALUES (?,?,?)",
                          (_now(), run_id, summary))
        self.conn.commit()

    # -- snapshots / equity ----------------------------------------------
    def record_snapshot(self, balance_cents: int, positions_value_cents: int) -> None:
        self.conn.execute(
            "INSERT INTO snapshots (ts, balance_cents, positions_value_cents,"
            " equity_cents) VALUES (?,?,?,?)",
            (_now(), balance_cents, positions_value_cents,
             balance_cents + positions_value_cents))
        self.conn.commit()

    def upsert_exchange_order(self, order: ExchangeOrder) -> None:
        self.conn.execute(
            "INSERT INTO exchange_orders (order_id, client_order_id, ticker, side, action,"
            " book_side, status, yes_price_microcents, no_price_microcents,"
            " filled_count_hundredths, remaining_count_hundredths, initial_count_hundredths,"
            " taker_fill_cost_microcents, maker_fill_cost_microcents,"
            " taker_fees_microcents, maker_fees_microcents, created_time, last_update_time)"
            " VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)"
            " ON CONFLICT(order_id) DO UPDATE SET"
            " client_order_id=excluded.client_order_id, ticker=excluded.ticker,"
            " side=excluded.side, action=excluded.action, book_side=excluded.book_side,"
            " status=excluded.status, yes_price_microcents=excluded.yes_price_microcents,"
            " no_price_microcents=excluded.no_price_microcents,"
            " filled_count_hundredths=excluded.filled_count_hundredths,"
            " remaining_count_hundredths=excluded.remaining_count_hundredths,"
            " initial_count_hundredths=excluded.initial_count_hundredths,"
            " taker_fill_cost_microcents=excluded.taker_fill_cost_microcents,"
            " maker_fill_cost_microcents=excluded.maker_fill_cost_microcents,"
            " taker_fees_microcents=excluded.taker_fees_microcents,"
            " maker_fees_microcents=excluded.maker_fees_microcents,"
            " created_time=excluded.created_time, last_update_time=excluded.last_update_time",
            (
                order.order_id, order.client_order_id, order.ticker, order.side,
                order.action, order.book_side, order.status,
                order.yes_price_microcents, order.no_price_microcents,
                order.filled_count_hundredths, order.remaining_count_hundredths,
                order.initial_count_hundredths, order.taker_fill_cost_microcents,
                order.maker_fill_cost_microcents, order.taker_fees_microcents,
                order.maker_fees_microcents, order.created_time, order.last_update_time,
            ),
        )
        self.conn.commit()

    def upsert_fill(self, fill: ExchangeFill) -> None:
        self.conn.execute(
            "INSERT INTO fills (fill_id, order_id, ticker, side, action, book_side,"
            " count_hundredths, yes_price_microcents, no_price_microcents, is_taker,"
            " fee_microcents, created_time) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)"
            " ON CONFLICT(fill_id) DO UPDATE SET order_id=excluded.order_id,"
            " ticker=excluded.ticker, side=excluded.side, action=excluded.action,"
            " book_side=excluded.book_side, count_hundredths=excluded.count_hundredths,"
            " yes_price_microcents=excluded.yes_price_microcents,"
            " no_price_microcents=excluded.no_price_microcents,"
            " is_taker=excluded.is_taker, fee_microcents=excluded.fee_microcents,"
            " created_time=excluded.created_time",
            (
                fill.fill_id, fill.order_id, fill.ticker, fill.side, fill.action,
                fill.book_side, fill.count_hundredths, fill.yes_price_microcents,
                fill.no_price_microcents, fill.is_taker, fill.fee_microcents,
                fill.created_time,
            ),
        )
        self.conn.commit()

    def upsert_settlement(self, settlement: ExchangeSettlement) -> None:
        self.conn.execute(
            "INSERT INTO settlements (ticker, market_result, yes_count_hundredths,"
            " yes_total_cost_microcents, no_count_hundredths, no_total_cost_microcents,"
            " revenue_microcents, fee_microcents, settlement_value_microcents, settled_time)"
            " VALUES (?,?,?,?,?,?,?,?,?,?)"
            " ON CONFLICT(ticker, settled_time) DO UPDATE SET"
            " market_result=excluded.market_result,"
            " yes_count_hundredths=excluded.yes_count_hundredths,"
            " yes_total_cost_microcents=excluded.yes_total_cost_microcents,"
            " no_count_hundredths=excluded.no_count_hundredths,"
            " no_total_cost_microcents=excluded.no_total_cost_microcents,"
            " revenue_microcents=excluded.revenue_microcents,"
            " fee_microcents=excluded.fee_microcents,"
            " settlement_value_microcents=excluded.settlement_value_microcents",
            (
                settlement.ticker, settlement.market_result,
                settlement.yes_count_hundredths,
                settlement.yes_total_cost_microcents,
                settlement.no_count_hundredths,
                settlement.no_total_cost_microcents, settlement.revenue_microcents,
                settlement.fee_microcents, settlement.settlement_value_microcents,
                settlement.settled_time,
            ),
        )
        self.conn.commit()

    def record_portfolio_snapshot(self, snapshot: CalculatedSnapshot) -> int:
        cur = self.conn.execute(
            "INSERT INTO portfolio_snapshots (ts, available_balance_microcents,"
            " conservative_position_value_microcents, reported_position_value_microcents,"
            " open_order_reserve_microcents, account_equity_microcents)"
            " VALUES (?,?,?,?,?,?)",
            (
                _now(), snapshot.available_balance_microcents,
                snapshot.conservative_position_value_microcents,
                snapshot.reported_position_value_microcents,
                snapshot.open_order_reserve_microcents,
                snapshot.account_equity_microcents,
            ),
        )
        self.conn.commit()
        return cur.lastrowid

    # -- weather collector -------------------------------------------------
    def record_weather_observation(self, observation) -> int:
        cur = self.conn.execute(
            "INSERT INTO weather_observations (station, target_date, forecast_issued_at,"
            " forecast_high, model_probability, candidate_ticker, rule_text_hash,"
            " strike_description, final_reported_high, final_yes_outcome)"
            " VALUES (?,?,?,?,?,?,?,?,?,?)"
            " ON CONFLICT(station, target_date, forecast_issued_at) DO NOTHING",
            (
                observation.station,
                observation.target_date.isoformat(),
                observation.forecast_issued_at.isoformat(),
                observation.forecast_high,
                str(observation.model_probability) if observation.model_probability is not None else None,
                observation.candidate_ticker,
                observation.rule_text_hash,
                observation.strike.description(),
                observation.final_reported_high,
                int(observation.final_yes_outcome) if observation.final_yes_outcome is not None else None,
            ),
        )
        self.conn.commit()
        if cur.lastrowid:
            return cur.lastrowid
        row = self.conn.execute(
            "SELECT id FROM weather_observations WHERE station=? AND target_date=? AND forecast_issued_at=?",
            (observation.station, observation.target_date.isoformat(), observation.forecast_issued_at.isoformat()),
        ).fetchone()
        assert row is not None
        return row["id"]

    def record_candidate_evaluation(self, evaluation) -> int:
        cur = self.conn.execute(
            "INSERT INTO candidate_evaluations (ts, candidate_ticker, station, target_date,"
            " model_probability, side, passive_price_microcents, net_edge_microcents,"
            " yes_bids, yes_asks, allowed, reason) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
            (
                _now(),
                evaluation.candidate_ticker,
                evaluation.station,
                evaluation.target_date.isoformat(),
                str(evaluation.model_probability) if evaluation.model_probability is not None else None,
                evaluation.side,
                evaluation.passive_price_microcents,
                evaluation.net_edge_microcents,
                json.dumps(evaluation.yes_bids, separators=(",", ":")),
                json.dumps(evaluation.yes_asks, separators=(",", ":")),
                int(evaluation.allowed),
                evaluation.reason,
            ),
        )
        self.conn.commit()
        return cur.lastrowid

    def weather_observations(self) -> list[dict]:
        rows = self.conn.execute("SELECT * FROM weather_observations ORDER BY id").fetchall()
        return [dict(row) for row in rows]

    @staticmethod
    def _observation_from_row(row):
        from .evaluation import BetweenInclusive, GreaterThan, LessThanOrEqual, WeatherObservation

        target_date = date.fromisoformat(row["target_date"])
        issued_at = datetime.fromisoformat(row["forecast_issued_at"].replace("Z", "+00:00"))
        parts = row["strike_description"].split(":")
        if parts[0] == "greater_than" and len(parts) == 2:
            strike = GreaterThan(int(parts[1]))
        elif parts[0] == "less_than_or_equal" and len(parts) == 2:
            strike = LessThanOrEqual(int(parts[1]))
        elif parts[0] == "between_inclusive" and len(parts) == 3:
            strike = BetweenInclusive(int(parts[1]), int(parts[2]))
        else:
            raise ValueError(f"unknown stored strike description: {row['strike_description']!r}")
        return WeatherObservation(
            station=row["station"], target_date=target_date, forecast_issued_at=issued_at,
            forecast_high=row["forecast_high"],
            model_probability=Decimal(row["model_probability"]) if row["model_probability"] is not None else None,
            candidate_ticker=row["candidate_ticker"], rule_text_hash=row["rule_text_hash"],
            strike=strike, final_reported_high=row["final_reported_high"],
            final_yes_outcome=bool(row["final_yes_outcome"]) if row["final_yes_outcome"] is not None else None,
        )

    def unresolved_weather_observations_before(self, now: datetime):
        """Expired forecast samples awaiting a source-verified final high."""
        rows = self.conn.execute(
            "SELECT * FROM weather_observations WHERE final_reported_high IS NULL "
            "AND target_date < ? ORDER BY target_date, id",
            (now.date().isoformat(),),
        ).fetchall()
        return [self._observation_from_row(row) for row in rows]

    def resolve_weather_observation(self, observation, final_high: int) -> bool:
        """Persist one source-verified high without changing an existing outcome."""
        if isinstance(final_high, bool) or not isinstance(final_high, int):
            raise ValueError("final high must be an integer")
        final_yes_outcome = int(observation.strike.resolves_yes(final_high))
        cur = self.conn.execute(
            "UPDATE weather_observations SET final_reported_high=?, final_yes_outcome=? "
            "WHERE station=? AND target_date=? AND forecast_issued_at=? "
            "AND final_reported_high IS NULL",
            (
                final_high, final_yes_outcome, observation.station,
                observation.target_date.isoformat(), observation.forecast_issued_at.isoformat(),
            ),
        )
        self.conn.commit()
        return cur.rowcount == 1

    def candidate_evaluations(self) -> list[dict]:
        rows = self.conn.execute("SELECT * FROM candidate_evaluations ORDER BY id").fetchall()
        return [dict(row) for row in rows]

    def observations_for(self, station: str, lead_bucket: int):
        """Return one station/forecast-lead calibration group.

        Lead is measured in whole calendar days so candidate selection remains
        stable across daylight-saving changes and forecast issue times.
        """
        if lead_bucket < 0:
            return []
        rows = self.conn.execute(
            "SELECT * FROM weather_observations WHERE station = ? ORDER BY forecast_issued_at, id",
            (station,),
        ).fetchall()
        observations = []
        for row in rows:
            target_date = date.fromisoformat(row["target_date"])
            issued_at = datetime.fromisoformat(row["forecast_issued_at"].replace("Z", "+00:00"))
            if (target_date - issued_at.date()).days != lead_bucket:
                continue
            observations.append(self._observation_from_row(row))
        return observations

    def candidate_evaluation_count(self) -> int:
        return self.conn.execute("SELECT COUNT(*) FROM candidate_evaluations").fetchone()[0]

    def equity_peak_cents(self) -> int | None:
        row = self.conn.execute("SELECT MAX(equity_cents) AS m FROM snapshots").fetchone()
        return row["m"]

    def latest_equity_cents(self) -> int | None:
        row = self.conn.execute(
            "SELECT equity_cents FROM snapshots ORDER BY id DESC LIMIT 1").fetchone()
        return row["equity_cents"] if row else None

    def equity_at_day_start_cents(self, day_utc: str) -> int | None:
        """First snapshot of the given UTC date, else the last snapshot before it."""
        day_end = day_utc[:10] + "T23:59:59.999999+00:00"
        row = self.conn.execute(
            "SELECT equity_cents FROM snapshots WHERE ts >= ? AND ts < ?"
            " ORDER BY id ASC LIMIT 1",
            (day_utc, day_end)).fetchone()
        if row:
            return row["equity_cents"]
        row = self.conn.execute(
            "SELECT equity_cents FROM snapshots WHERE ts < ? ORDER BY id DESC LIMIT 1",
            (day_utc,)).fetchone()
        return row["equity_cents"] if row else None

    def portfolio_equity_peak_microcents(self) -> int | None:
        row = self.conn.execute(
            "SELECT MAX(account_equity_microcents) AS m FROM portfolio_snapshots"
        ).fetchone()
        return row["m"]

    def portfolio_equity_at_day_start_microcents(self, day_utc: str) -> int | None:
        """First reconciled equity on the UTC day, or the preceding close."""
        day_end = day_utc[:10] + "T23:59:59.999999+00:00"
        row = self.conn.execute(
            "SELECT account_equity_microcents FROM portfolio_snapshots"
            " WHERE ts >= ? AND ts < ? ORDER BY id ASC LIMIT 1",
            (day_utc, day_end),
        ).fetchone()
        if row:
            return row["account_equity_microcents"]
        row = self.conn.execute(
            "SELECT account_equity_microcents FROM portfolio_snapshots"
            " WHERE ts < ? ORDER BY id DESC LIMIT 1",
            (day_utc,),
        ).fetchone()
        return row["account_equity_microcents"] if row else None

    # -- flags -------------------------------------------------------------
    def set_flag(self, name: str, value: str) -> None:
        self.conn.execute(
            "INSERT INTO flags (name, value) VALUES (?,?)"
            " ON CONFLICT(name) DO UPDATE SET value=excluded.value", (name, value))
        self.conn.commit()

    def get_flag(self, name: str) -> str | None:
        row = self.conn.execute("SELECT value FROM flags WHERE name=?", (name,)).fetchone()
        return row["value"] if row else None

    # -- reporting -----------------------------------------------------------
    def decisions_for_report(self, day_utc: str) -> list[dict]:
        rows = self.conn.execute(
            "SELECT * FROM decisions WHERE ts >= ? AND ts < ? ORDER BY id",
            (day_utc, day_utc[:10] + "T23:59:59.999999+00:00")).fetchall()
        return [dict(r) for r in rows]

    def snapshots_for_day(self, day_utc: str) -> list[dict]:
        rows = self.conn.execute(
            "SELECT * FROM snapshots WHERE ts >= ? AND ts < ? ORDER BY id",
            (day_utc, day_utc[:10] + "T23:59:59.999999+00:00")).fetchall()
        return [dict(r) for r in rows]

    def portfolio_snapshots_for_day(self, day_utc: str) -> list[dict]:
        rows = self.conn.execute(
            "SELECT * FROM portfolio_snapshots WHERE ts >= ? AND ts < ? ORDER BY id",
            (day_utc, day_utc[:10] + "T23:59:59.999999+00:00"),
        ).fetchall()
        return [dict(row) for row in rows]

    def submitted_orders_for_day(self, day_utc: str) -> list[dict]:
        rows = self.conn.execute(
            "SELECT * FROM exchange_orders WHERE created_time >= ? AND created_time < ? ORDER BY id",
            (day_utc, day_utc[:10] + "T23:59:59.999999+00:00"),
        ).fetchall()
        return [dict(row) for row in rows]

    def settlements_for_day(self, day_utc: str) -> list[dict]:
        rows = self.conn.execute(
            "SELECT * FROM settlements WHERE settled_time >= ? AND settled_time < ? ORDER BY id",
            (day_utc, day_utc[:10] + "T23:59:59.999999+00:00"),
        ).fetchall()
        return [dict(row) for row in rows]

    def count_rows(self, table: str) -> int:
        allowed = {
            "decisions", "orders", "snapshots", "flags", "runs", "exchange_orders",
            "fills", "settlements", "portfolio_snapshots", "weather_observations",
            "candidate_evaluations",
        }
        if table not in allowed:
            raise ValueError(f"unsupported table: {table}")
        return self.conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
