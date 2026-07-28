"""Per-day forecast uncertainty from ensemble spread.

Why this exists: probability_from_empirical_errors (evaluation.py) applies
one pooled historical error distribution to every day. Real forecast
uncertainty is not constant — a stagnant summer airmass might be +/-1F
while a frontal passage is +/-6F. The blend publishes its own per-day
spread (NBS `xnd` for the daily max/min), and the market almost certainly
prices that variation. A pooled distribution necessarily overprices tails
on calm days and underprices them on volatile ones.

Two estimators, both fixed in advance rather than chosen after seeing
results:

  raw        N(forecast, spread) — the blend's uncertainty, untouched.
  calibrated N(forecast + bias, inflation * spread), where bias and
             inflation are fit on TRAINING data only. Ensemble spread is
             usually under-dispersive, so inflation is typically > 1.

Probabilities are computed by summing the discrete per-degree mass and
asking the Strike itself whether each integer resolves YES. That keeps
this correct for every strike type — above, below, and brackets — instead
of hand-deriving a formula per type.
"""

from __future__ import annotations

import math
import statistics
from dataclasses import dataclass
from decimal import Decimal
from typing import Sequence

from .evaluation import Strike

# Clamp so a degenerate spread can never produce a point mass (probability
# 0 or 1), which would make the model bet the farm on a rounding artifact.
MIN_SIGMA = 0.75
PROBABILITY_FLOOR = Decimal("0.001")
PROBABILITY_CEILING = Decimal("0.999")
_TAIL_SIGMAS = 6


@dataclass(frozen=True)
class EnsembleCorrection:
    """Training-fit adjustment applied to raw blend guidance."""
    bias: float = 0.0
    inflation: float = 1.0


def _normal_cdf(x: float, mu: float, sigma: float) -> float:
    return 0.5 * (1 + math.erf((x - mu) / (sigma * math.sqrt(2))))


def probability_from_ensemble(
    forecast_high: int,
    spread: float,
    strike: Strike,
    correction: EnsembleCorrection | None = None,
) -> Decimal:
    """P(strike resolves YES) under N(forecast + bias, inflation * spread)."""
    correction = correction or EnsembleCorrection()
    mu = forecast_high + correction.bias
    sigma = max(spread * correction.inflation, MIN_SIGMA)

    low = int(math.floor(mu - _TAIL_SIGMAS * sigma))
    high = int(math.ceil(mu + _TAIL_SIGMAS * sigma))

    total = 0.0
    yes = 0.0
    for degree in range(low, high + 1):
        mass = (_normal_cdf(degree + 0.5, mu, sigma)
                - _normal_cdf(degree - 0.5, mu, sigma))
        total += mass
        if strike.resolves_yes(degree):
            yes += mass
    if total <= 0:
        return Decimal("0.5")
    probability = Decimal(str(yes / total))
    return min(max(probability, PROBABILITY_FLOOR), PROBABILITY_CEILING)


def fit_ensemble_correction(
    samples: Sequence[tuple[int, float, int]],
) -> EnsembleCorrection:
    """Fit (bias, inflation) from training triples of (forecast, spread, actual).

    bias      corrects a systematic warm/cold lean in the guidance.
    inflation rescales the published spread so its width matches the error
              spread actually realized — the standard fix for an
              under-dispersive ensemble.
    """
    usable = [(f, s, a) for f, s, a in samples if s and s > 0]
    if len(usable) < 2:
        return EnsembleCorrection()
    errors = [actual - forecast for forecast, _, actual in usable]
    spreads = [spread for _, spread, _ in usable]
    bias = statistics.fmean(errors)
    realized_sigma = statistics.pstdev(errors)
    mean_spread = statistics.fmean(spreads)
    if mean_spread <= 0 or realized_sigma <= 0:
        return EnsembleCorrection(bias=bias)
    return EnsembleCorrection(bias=bias, inflation=realized_sigma / mean_spread)
