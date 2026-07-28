"""Kalshi trading fees and edge math. All money is integer cents."""

import math


def fee_cents(price_cents: int, count: int) -> int:
    """Kalshi fee: ceil(0.07 * count * P * (1-P)) rounded up to the next cent."""
    return math.ceil(7 * count * price_cents * (100 - price_cents) / 10_000)


def expected_edge_cents(prob: float, price_cents: int, count: int) -> int:
    """Expected value in cents of buying `count` contracts at `price_cents`
    when the true probability of payout is `prob`, net of fees."""
    ev = prob * 100 * count - price_cents * count - fee_cents(price_cents, count)
    return math.floor(ev)
