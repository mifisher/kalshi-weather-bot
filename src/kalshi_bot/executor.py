"""Collector-safe submission of one deterministic demo order."""

import logging
import uuid

from .domain import ExchangeOrder
from .evaluation import CandidateEvaluation, ONE_CONTRACT_HUNDREDTHS
from .journal import Journal
from .kalshi_client import KalshiClient
from .risk import EconomicIntent, RiskSnapshot


log = logging.getLogger(__name__)

_VALID_INTENTS = frozenset(("buy_yes", "buy_no", "reduce_yes", "reduce_no"))


def execute_demo_order(
    evaluation: CandidateEvaluation,
    snapshot: RiskSnapshot,
    settings,
    client: KalshiClient,
    journal: Journal,
) -> ExchangeOrder | None:
    """Submit one passive demo order only after every independent write guard."""
    if not evaluation.allowed or settings.mode != "demo_order":
        return None
    if evaluation.candidate_ticker in snapshot.resting_tickers:
        log.info("Skipping %s: order already resting", evaluation.candidate_ticker)
        return None
    if (
        evaluation.side not in _VALID_INTENTS
        or evaluation.passive_price_microcents is None
    ):
        log.warning("Skipping malformed eligible evaluation for %s", evaluation.candidate_ticker)
        return None

    settings.require_demo_write()
    intent: EconomicIntent = evaluation.side
    order = client.create_passive_order(
        intent=intent,
        ticker=evaluation.candidate_ticker,
        count_hundredths=ONE_CONTRACT_HUNDREDTHS,
        limit_price_microcents=evaluation.passive_price_microcents,
        client_order_id=uuid.uuid4().hex,
        reduce_only=intent.startswith("reduce_"),
    )
    # The returned exchange lifecycle is authoritative; do not invent a
    # placed or filled state before the next reconciliation cycle.
    journal.upsert_exchange_order(order)
    return order


def execute(*_args, **_kwargs) -> dict:
    """Disable the legacy free-form order path until Task 8 replaces it."""
    log.warning("Legacy free-form execution is disabled; no orders submitted")
    return {"submitted": 0, "rejected": 0, "dry_run": 0, "errors": 0}
