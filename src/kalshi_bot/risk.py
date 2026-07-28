"""Hard demo-risk guardrails based on signed economic exposure."""

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from types import MappingProxyType
from typing import Literal, Mapping

from .config import Limits
from .domain import HUNDREDTHS_PER_CONTRACT, MICROCENTS_PER_CENT, MICROCENTS_PER_DOLLAR
from .journal import Journal


EconomicIntent = Literal["buy_yes", "buy_no", "reduce_yes", "reduce_no"]

_SIGNED_YES_DELTA: dict[EconomicIntent, int] = {
    "buy_yes": 1,
    "buy_no": -1,
    "reduce_yes": -1,
    "reduce_no": 1,
}
_VALID_INTENTS = frozenset(_SIGNED_YES_DELTA)


def _now() -> datetime:
    return datetime.now(timezone.utc)


@dataclass(frozen=True)
class RiskSnapshot:
    """Immutable exchange-truth input for one risk decision.

    Signed positions are YES-contract hundredths: a negative value is long NO.
    The reserve is reconciliation's existing resting-order reserve, and
    ``resting_tickers`` is used by the executor to prevent duplicate writes.
    """

    equity_microcents: int
    signed_positions_hundredths: Mapping[str, int]
    reserved_microcents: int
    resting_tickers: frozenset[str]

    def __post_init__(self) -> None:
        object.__setattr__(
            self,
            "signed_positions_hundredths",
            MappingProxyType(dict(self.signed_positions_hundredths)),
        )
        object.__setattr__(self, "resting_tickers", frozenset(self.resting_tickers))


def _ceil_div(numerator: int, denominator: int) -> int:
    return (numerator + denominator - 1) // denominator


def _fee_microcents(price_microcents: int, count_hundredths: int) -> int:
    """Kalshi's exact fee formula, conservatively rounded up to a cent."""
    numerator = (
        7
        * count_hundredths
        * price_microcents
        * (MICROCENTS_PER_DOLLAR - price_microcents)
    )
    denominator = 10_000 * MICROCENTS_PER_DOLLAR
    return _ceil_div(numerator, denominator * MICROCENTS_PER_CENT) * MICROCENTS_PER_CENT


def _collateral_microcents(
    intent: EconomicIntent,
    count_hundredths: int,
    limit_price_microcents: int,
) -> int:
    price = (
        limit_price_microcents
        if intent == "buy_yes"
        else MICROCENTS_PER_DOLLAR - limit_price_microcents
    )
    return (
        _ceil_div(price * count_hundredths, HUNDREDTHS_PER_CONTRACT)
        + _fee_microcents(price, count_hundredths)
    )


def _cap_microcents(equity_microcents: int, fraction: float) -> int:
    return int(Decimal(equity_microcents) * Decimal(str(fraction)))


class RiskEngine:
    def __init__(self, limits: Limits, journal: Journal, halt_file):
        self.limits = limits
        self.journal = journal
        self.halt_file = halt_file

    # -- run-level gate --------------------------------------------------
    def pre_run_check(self, equity_microcents: int) -> tuple[bool, str]:
        if self.halt_file.exists():
            return False, "kill switch: HALT file present"

        if self.journal.get_flag("permanent_halt"):
            return False, f"permanent halt: {self.journal.get_flag('permanent_halt')}"

        halt_until = self.journal.get_flag("halt_until")
        if halt_until and _now() < datetime.fromisoformat(halt_until):
            return False, f"daily-loss halt until {halt_until}"

        peak = self.journal.portfolio_equity_peak_microcents()
        if peak and equity_microcents < peak * (1 - self.limits.max_drawdown_frac):
            reason = (
                f"drawdown breached: equity {equity_microcents} < "
                f"{1 - self.limits.max_drawdown_frac:.0%} of peak {peak}"
            )
            self.journal.set_flag("permanent_halt", reason)
            return False, f"permanent halt: {reason}"

        day_start = _now().date().isoformat() + "T00:00:00+00:00"
        start_equity = self.journal.portfolio_equity_at_day_start_microcents(day_start)
        if start_equity and equity_microcents < start_equity * (1 - self.limits.daily_loss_frac):
            until = (_now() + timedelta(hours=24)).isoformat()
            self.journal.set_flag("halt_until", until)
            return False, f"daily loss limit hit; halted until {until}"

        return True, "ok"

    # -- signed economic-exposure gate ---------------------------------
    def check(
        self,
        intent: EconomicIntent,
        ticker: str,
        count_hundredths: int,
        limit_price_microcents: int,
        snapshot: RiskSnapshot,
    ) -> tuple[bool, str]:
        if intent not in _VALID_INTENTS:
            return False, f"sanity: unknown economic intent {intent!r}"
        if not isinstance(limit_price_microcents, int) or isinstance(
            limit_price_microcents, bool
        ):
            return False, "sanity: limit price must be an integer fixed-point value"
        if not isinstance(count_hundredths, int) or isinstance(count_hundredths, bool):
            return False, "sanity: count must be an integer fixed-point value"
        if not 0 < limit_price_microcents < MICROCENTS_PER_DOLLAR:
            return False, (
                "sanity: limit price "
                f"{limit_price_microcents} outside 1..{MICROCENTS_PER_DOLLAR - 1}"
            )
        if not 0 < count_hundredths <= self.limits.max_count * HUNDREDTHS_PER_CONTRACT:
            return False, (
                "sanity: count "
                f"{count_hundredths} outside 1..{self.limits.max_count * HUNDREDTHS_PER_CONTRACT}"
            )

        current = snapshot.signed_positions_hundredths.get(ticker, 0)
        delta = _SIGNED_YES_DELTA[intent] * count_hundredths
        proposed = current + delta
        if intent == "reduce_yes" and not (current > 0 and 0 <= proposed < current):
            return False, "cannot reduce YES without sufficient long YES inventory"
        if intent == "reduce_no" and not (current < 0 and current < proposed <= 0):
            return False, "cannot reduce NO without sufficient long NO inventory"
        if intent.startswith("reduce_"):
            return True, "ok"

        new_collateral = _collateral_microcents(
            intent, count_hundredths, limit_price_microcents
        )
        existing_market_collateral = (
            abs(current) * MICROCENTS_PER_DOLLAR // HUNDREDTHS_PER_CONTRACT
        )
        market_cap = _cap_microcents(
            snapshot.equity_microcents, self.limits.max_market_frac
        )
        if existing_market_collateral + new_collateral > market_cap:
            return False, (
                "per-market cap: "
                f"{existing_market_collateral} held + {new_collateral} new > {market_cap}"
            )

        existing_total_collateral = sum(
            abs(position) * MICROCENTS_PER_DOLLAR // HUNDREDTHS_PER_CONTRACT
            for position in snapshot.signed_positions_hundredths.values()
        )
        total_cap = _cap_microcents(
            snapshot.equity_microcents, self.limits.max_deployed_frac
        )
        total = existing_total_collateral + snapshot.reserved_microcents + new_collateral
        if total > total_cap:
            return False, f"total exposure: {total} > {total_cap}"

        return True, "ok"
