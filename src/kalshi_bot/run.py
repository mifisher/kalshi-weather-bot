"""Reconciliation-first deterministic demo weather collection."""

import argparse
import logging
import os
import sys
from datetime import datetime, timezone
import requests

from .config import Settings
from .domain import MICROCENTS_PER_DOLLAR
from .evaluation import (
    CandidateEvaluation,
    ONE_CONTRACT_HUNDREDTHS,
    evaluate_candidate,
    observation_from_candidate,
)
from .executor import execute_demo_order
from .journal import Journal
from .kalshi_client import KalshiClient
from .portfolio import OrderBook
from .reconcile import reconcile_with_risk_snapshot
from .risk import RiskEngine, RiskSnapshot
from .scanner import WeatherCandidate, scan_weather
from .weather import resolve_pending_weather_observations


log = logging.getLogger("kalshi_bot")


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _lead_bucket(candidate: WeatherCandidate) -> int | None:
    lead_days = (candidate.target_date - candidate.forecast.issued_at.date()).days
    return lead_days if lead_days >= 0 else None


def _candidate_book(client: KalshiClient, ticker: str) -> OrderBook:
    raw = client.get_orderbook(ticker, depth=1)
    return OrderBook(
        ticker=ticker,
        yes_bids=tuple(raw.get("yes", ())),
        yes_asks=tuple(
            (MICROCENTS_PER_DOLLAR - price_microcents, count_hundredths)
            for price_microcents, count_hundredths in raw.get("no", ())
        ),
    )


def run_once(settings: Settings) -> int:
    """Reconcile, collect/evaluate candidates, optionally submit, then reconcile."""
    journal = Journal(settings.db_path)
    client = KalshiClient(settings.base_url, settings.prefix, settings.key_id, settings.private_key_pem())
    _, snapshot = reconcile_with_risk_snapshot(client, journal)
    risk = RiskEngine(settings.limits, journal, settings.halt_file)
    ok, reason = risk.pre_run_check(snapshot.equity_microcents)
    evaluated_count = 0
    submitted_count = 0
    session = requests.Session()
    try:
        # Resolution is collector-only data maintenance: it never contacts an
        # order endpoint and it leaves absent or ambiguous NWS reports open.
        resolve_pending_weather_observations(journal, utc_now(), session)
        if not ok:
            journal.record_run("halted", reason)
            log.warning("Run halted: %s", reason)
            if settings.mode == "demo_order":
                return 0
        for candidate in scan_weather(client, session, now=utc_now()):
            lead_bucket = _lead_bucket(candidate)
            if lead_bucket is None:
                log.warning("Skipping %s: negative forecast lead", candidate.ticker)
                continue
            history = journal.observations_for(candidate.station, lead_bucket)
            book = _candidate_book(client, candidate.ticker)
            result = evaluate_candidate(candidate, history, book, utc_now(), mode=settings.mode)
            evaluation = CandidateEvaluation.from_result(candidate, book, result)
            observation = observation_from_candidate(candidate)
            if observation is not None:
                journal.record_weather_observation(observation)

            if settings.mode == "demo_order" and evaluation.allowed:
                # A risk decision must use a single, fresh reconciliation rather
                # than a valuation and orders fetched at different times.
                _, snapshot = reconcile_with_risk_snapshot(client, journal)
                assert evaluation.side is not None
                assert evaluation.passive_price_microcents is not None
                allowed, risk_reason = risk.check(
                    evaluation.side, evaluation.candidate_ticker,
                    ONE_CONTRACT_HUNDREDTHS, evaluation.passive_price_microcents, snapshot,
                )
                if not allowed:
                    from dataclasses import replace
                    evaluation = replace(evaluation, allowed=False, reason=risk_reason)
                else:
                    submitted = execute_demo_order(evaluation, snapshot, settings, client, journal)
                    submitted_count += int(submitted is not None)
                    if submitted is not None:
                        # Refresh exchange truth before considering another candidate.
                        _, snapshot = reconcile_with_risk_snapshot(client, journal)

            journal.record_candidate_evaluation(evaluation)
            evaluated_count += 1
    finally:
        session.close()
        reconcile_with_risk_snapshot(client, journal)

    journal.record_run("collector", f"candidates={evaluated_count} submitted={submitted_count}")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--mode", choices=["collector", "demo_order"], help="override BOT_MODE")
    parser.add_argument("--report", action="store_true", help="print today's read-only report")
    parser.add_argument("--status", action="store_true",
                        help="print operational status and write reports/status.md")
    args = parser.parse_args(argv)

    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    if args.mode:
        os.environ["BOT_MODE"] = args.mode
    settings = Settings.load()

    if args.status:
        from .status import status_summary
        text = status_summary(Journal(settings.db_path), settings.mode, utc_now(),
                              cron_log=settings.home / "cron.log")
        reports = settings.home / "reports"
        reports.mkdir(exist_ok=True)
        (reports / "status.md").write_text(text)
        print(text)
        return 0

    if args.report:
        from .report import daily_report, write_report
        today = utc_now().date().isoformat()
        text = daily_report(Journal(settings.db_path), today)
        write_report(settings.home, today, text)
        print(text)
        return 0

    try:
        return run_once(settings)
    except Exception:
        log.exception("run failed")
        try:
            Journal(settings.db_path).record_run("error", "unhandled exception; see logs")
        except Exception:
            pass
        return 1


if __name__ == "__main__":
    sys.exit(main())
