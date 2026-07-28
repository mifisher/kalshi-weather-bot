"""Deterministic weather calibration and collector-only eligibility checks."""

from dataclasses import dataclass, replace
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal, ROUND_FLOOR
import hashlib
from typing import Protocol, Sequence

from .domain import MICROCENTS_PER_CENT, MICROCENTS_PER_DOLLAR
from .fees import fee_cents
from .portfolio import OrderBook
from .scanner import WeatherCandidate


TICK_MICROCENTS = MICROCENTS_PER_CENT
ONE_CONTRACT_HUNDREDTHS = 100
CALIBRATION_MINIMUM = 100
CALIBRATION_THRESHOLD = Decimal("0.05")


class Strike(Protocol):
    def resolves_yes(self, high_fahrenheit: int) -> bool: ...

    def description(self) -> str: ...


@dataclass(frozen=True)
class GreaterThan:
    value: int

    def resolves_yes(self, high_fahrenheit: int) -> bool:
        return high_fahrenheit > self.value

    def description(self) -> str:
        return f"greater_than:{self.value}"


@dataclass(frozen=True)
class LessThanOrEqual:
    value: int

    def resolves_yes(self, high_fahrenheit: int) -> bool:
        return high_fahrenheit <= self.value

    def description(self) -> str:
        return f"less_than_or_equal:{self.value}"


@dataclass(frozen=True)
class BetweenInclusive:
    lower: int
    upper: int

    def resolves_yes(self, high_fahrenheit: int) -> bool:
        return self.lower <= high_fahrenheit <= self.upper

    def description(self) -> str:
        return f"between_inclusive:{self.lower}:{self.upper}"


@dataclass(frozen=True)
class WeatherObservation:
    station: str
    target_date: date
    forecast_issued_at: datetime
    forecast_high: int
    model_probability: Decimal | None
    candidate_ticker: str
    rule_text_hash: str
    strike: Strike
    final_reported_high: int | None
    final_yes_outcome: bool | None

    @property
    def resolved(self) -> bool:
        return self.final_reported_high is not None and self.final_yes_outcome is not None


@dataclass(frozen=True)
class EligibilityResult:
    allowed: bool
    reason: str
    model_probability: Decimal | None = None
    side: str | None = None
    passive_price_microcents: int | None = None
    net_edge_microcents: int | None = None


@dataclass(frozen=True)
class CandidateEvaluation:
    candidate_ticker: str
    station: str
    target_date: date
    model_probability: Decimal | None
    side: str | None
    passive_price_microcents: int | None
    net_edge_microcents: int | None
    yes_bids: tuple[tuple[int, int], ...]
    yes_asks: tuple[tuple[int, int], ...]
    allowed: bool
    reason: str

    @classmethod
    def from_result(
        cls,
        candidate: WeatherCandidate,
        book: OrderBook,
        result: EligibilityResult,
    ) -> "CandidateEvaluation":
        return cls(
            candidate_ticker=candidate.ticker,
            station=candidate.station,
            target_date=candidate.target_date,
            model_probability=result.model_probability,
            side=result.side,
            passive_price_microcents=result.passive_price_microcents,
            net_edge_microcents=result.net_edge_microcents,
            yes_bids=tuple((level.price_microcents, level.count_hundredths) for level in book.yes_bids),
            yes_asks=tuple((level.price_microcents, level.count_hundredths) for level in book.yes_asks),
            allowed=result.allowed,
            reason=result.reason,
        )


def _resolved_outcome(observation: WeatherObservation) -> bool:
    if not observation.resolved:
        raise ValueError("calibration metrics require resolved observations")
    assert observation.final_yes_outcome is not None
    return observation.final_yes_outcome


def split_by_issue_time(
    observations: Sequence[WeatherObservation],
    training_fraction: Decimal = Decimal("0.80"),
) -> tuple[tuple[WeatherObservation, ...], tuple[WeatherObservation, ...]]:
    if not Decimal("0") < training_fraction < Decimal("1"):
        raise ValueError("training_fraction must be between zero and one")
    ordered = tuple(sorted(observations, key=lambda observation: observation.forecast_issued_at))
    training_count = int(Decimal(len(ordered)) * training_fraction)
    return ordered[:training_count], ordered[training_count:]


def probability_from_empirical_errors(
    forecast_high: int,
    strike: Strike,
    training: Sequence[WeatherObservation],
) -> Decimal:
    """Estimate YES probability from training-only integer forecast errors.

    One Laplace pseudo-observation is assigned to each outcome so a previously
    unseen outcome never becomes an exact zero or one probability.
    """
    successes = sum(
        1
        for observation in training
        if observation.final_reported_high is not None
        and strike.resolves_yes(
            forecast_high + observation.final_reported_high - observation.forecast_high
        )
    )
    return Decimal(successes + 1) / Decimal(len(training) + 2)


def expected_calibration_error(
    observations: Sequence[WeatherObservation],
    bins: int = 5,
) -> Decimal:
    if bins <= 0:
        raise ValueError("bins must be positive")
    scored = tuple(observations)
    if not scored:
        return Decimal("0")

    grouped: list[list[WeatherObservation]] = [[] for _ in range(bins)]
    for observation in scored:
        if observation.model_probability is None:
            raise ValueError("calibration metrics require model probabilities")
        probability = observation.model_probability
        if not Decimal("0") <= probability <= Decimal("1"):
            raise ValueError("model probability must be between zero and one")
        bin_index = min(int(probability * bins), bins - 1)
        grouped[bin_index].append(observation)

    total = Decimal(len(scored))
    error = Decimal("0")
    for group in grouped:
        if not group:
            continue
        count = Decimal(len(group))
        mean_probability = sum(
            (observation.model_probability for observation in group), Decimal("0")
        ) / count
        mean_outcome = sum(Decimal(int(_resolved_outcome(observation))) for observation in group) / count
        error += (count / total) * abs(mean_probability - mean_outcome)
    return error


def brier_score(observations: Sequence[WeatherObservation]) -> Decimal:
    scored = tuple(observations)
    if not scored:
        return Decimal("0")
    squared_errors = []
    for observation in scored:
        if observation.model_probability is None:
            raise ValueError("calibration metrics require model probabilities")
        error = observation.model_probability - Decimal(int(_resolved_outcome(observation)))
        squared_errors.append(error * error)
    return sum(squared_errors, Decimal("0")) / Decimal(len(scored))


def climatology_brier_score(
    training: Sequence[WeatherObservation],
    holdout: Sequence[WeatherObservation],
) -> Decimal:
    if not training:
        raise ValueError("climatology baseline requires training observations")
    baseline_probability = sum(
        (Decimal(int(_resolved_outcome(observation))) for observation in training), Decimal("0")
    ) / Decimal(len(training))
    baseline_holdout = tuple(
        replace(observation, model_probability=baseline_probability) for observation in holdout
    )
    return brier_score(baseline_holdout)


def _candidate_strike(candidate: WeatherCandidate) -> Strike | None:
    if candidate.floor_strike is not None and candidate.cap_strike is not None:
        return BetweenInclusive(candidate.floor_strike, candidate.cap_strike)
    if candidate.floor_strike is not None:
        return GreaterThan(candidate.floor_strike)
    if candidate.cap_strike is not None:
        return LessThanOrEqual(candidate.cap_strike)
    return None


def observation_from_candidate(candidate: WeatherCandidate) -> WeatherObservation | None:
    """Capture one forecast-error sample, independent of how many strikes exist."""
    strike = _candidate_strike(candidate)
    if strike is None:
        return None
    provenance = f"{candidate.ticker}\n{candidate.title}".encode("utf-8")
    return WeatherObservation(
        station=candidate.station,
        target_date=candidate.target_date,
        forecast_issued_at=candidate.forecast.issued_at,
        forecast_high=candidate.forecast_high,
        model_probability=Decimal(str(candidate.model_prob)),
        candidate_ticker=candidate.ticker,
        rule_text_hash=hashlib.sha256(provenance).hexdigest(),
        strike=strike,
        final_reported_high=None,
        final_yes_outcome=None,
    )


def _scored_holdout(
    training: Sequence[WeatherObservation],
    holdout: Sequence[WeatherObservation],
) -> tuple[WeatherObservation, ...]:
    return tuple(
        replace(
            observation,
            model_probability=probability_from_empirical_errors(
                observation.forecast_high, observation.strike, training
            ),
        )
        for observation in holdout
    )


def _parse_close_time(close_time: str) -> datetime | None:
    try:
        parsed = datetime.fromisoformat(close_time.replace("Z", "+00:00"))
    except ValueError:
        return None
    return parsed if parsed.tzinfo is not None else None


def _net_edge_microcents(probability: Decimal, passive_price_microcents: int) -> int:
    price_cents = passive_price_microcents // MICROCENTS_PER_CENT
    fee_microcents = fee_cents(price_cents, 1) * MICROCENTS_PER_CENT
    edge = (
        probability * MICROCENTS_PER_DOLLAR
        - passive_price_microcents
        - fee_microcents
        - 2 * TICK_MICROCENTS
    )
    return int(edge.to_integral_value(rounding=ROUND_FLOOR))


def _passive_options(
    candidate: WeatherCandidate,
    book: OrderBook,
    model_probability: Decimal,
) -> tuple[tuple[str, int, int], ...]:
    options: list[tuple[str, int, int]] = []
    proposed_yes_bid = candidate.yes_bid * MICROCENTS_PER_CENT
    if (
        0 < proposed_yes_bid < MICROCENTS_PER_DOLLAR
        and book.yes_bids
        and book.yes_bids[0].price_microcents == proposed_yes_bid
        and book.yes_bids[0].count_hundredths >= ONE_CONTRACT_HUNDREDTHS
        and book.yes_asks
        and proposed_yes_bid < book.yes_asks[0].price_microcents
    ):
        options.append(("buy_yes", proposed_yes_bid, _net_edge_microcents(model_probability, proposed_yes_bid)))
    proposed_no_bid = candidate.no_bid * MICROCENTS_PER_CENT
    proposed_yes_ask = MICROCENTS_PER_DOLLAR - proposed_no_bid
    if (
        0 < proposed_no_bid < MICROCENTS_PER_DOLLAR
        and book.yes_asks
        and book.yes_asks[0].price_microcents == proposed_yes_ask
        and book.yes_asks[0].count_hundredths >= ONE_CONTRACT_HUNDREDTHS
        and book.yes_bids
        and proposed_yes_ask > book.yes_bids[0].price_microcents
    ):
        options.append(("buy_no", proposed_no_bid, _net_edge_microcents(Decimal("1") - model_probability, proposed_no_bid)))
    return tuple(options)


def evaluate_candidate(
    candidate: WeatherCandidate,
    history: Sequence[WeatherObservation],
    book: OrderBook,
    now: datetime,
    *,
    mode: str = "collector",
) -> EligibilityResult:
    """Evaluate one rule-aligned candidate without submitting an order."""
    resolved_history = tuple(observation for observation in history if observation.resolved)
    if len(resolved_history) < CALIBRATION_MINIMUM:
        return EligibilityResult(
            False,
            f"insufficient calibration observations: {len(resolved_history)} < {CALIBRATION_MINIMUM}",
        )

    strike = _candidate_strike(candidate)
    if strike is None:
        return EligibilityResult(False, "candidate has no contract strike")

    training, holdout = split_by_issue_time(resolved_history)
    model_probability = probability_from_empirical_errors(candidate.forecast_high, strike, training)
    scored_holdout = _scored_holdout(training, holdout)
    if expected_calibration_error(scored_holdout, bins=5) > CALIBRATION_THRESHOLD:
        return EligibilityResult(False, "five-bin calibration error exceeds 0.05", model_probability)
    if brier_score(scored_holdout) >= climatology_brier_score(training, holdout):
        return EligibilityResult(False, "Brier score does not beat climatology baseline", model_probability)

    close_time = _parse_close_time(candidate.close_time)
    if close_time is None or close_time - now.astimezone(timezone.utc) < timedelta(hours=12):
        return EligibilityResult(False, "market is within twelve-hour close cutoff", model_probability)
    issued_at = candidate.forecast.issued_at
    if issued_at.tzinfo is None or now.astimezone(timezone.utc) - issued_at.astimezone(timezone.utc) > timedelta(hours=6):
        return EligibilityResult(False, "forecast is older than six hours", model_probability)

    options = _passive_options(candidate, book, model_probability)
    positive_options = tuple(option for option in options if option[2] > 0)
    if not positive_options:
        return EligibilityResult(False, "net edge does not clear fees and two-tick reserve", model_probability)
    side, passive_price_microcents, net_edge_microcents = max(positive_options, key=lambda option: option[2])
    if mode == "collector":
        return EligibilityResult(
            False,
            "collector mode",
            model_probability,
            side,
            passive_price_microcents,
            net_edge_microcents,
        )
    if mode != "demo_order":
        return EligibilityResult(False, "unsupported run mode", model_probability)
    return EligibilityResult(
        True,
        "eligible for one demo order",
        model_probability,
        side,
        passive_price_microcents,
        net_edge_microcents,
    )
