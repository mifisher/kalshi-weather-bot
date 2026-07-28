import pytest

from kalshi_bot.scanner import _market_prob
from kalshi_bot.weather import prob_above, prob_between


def test_floor_only_is_strictly_greater():
    # ">83" resolves YES at 84+: P should be P(T >= 84), not P(T >= 83)
    p = _market_prob({"floor_strike": 83, "cap_strike": None}, forecast=85.0)
    assert p == pytest.approx(prob_above(85.0, 84))
    assert p < prob_above(85.0, 83)


def test_cap_only_is_strictly_less():
    # "<95" resolves YES at 94 and below: P(T <= 94) = 1 - P(T >= 95)
    p = _market_prob({"floor_strike": None, "cap_strike": 95}, forecast=93.0)
    assert p == pytest.approx(1 - prob_above(93.0, 95))


def test_between_inclusive():
    p = _market_prob({"floor_strike": 84, "cap_strike": 85}, forecast=85.0)
    assert p == pytest.approx(prob_between(85.0, 84, 85))


def test_exhaustive_ladder_sums_to_one():
    # A full ladder: <84, 84-85, 86-87, >87 must cover probability 1
    f = 85.3
    parts = [
        _market_prob({"floor_strike": None, "cap_strike": 84}, f),   # <=83
        _market_prob({"floor_strike": 84, "cap_strike": 85}, f),     # 84-85
        _market_prob({"floor_strike": 86, "cap_strike": 87}, f),     # 86-87
        _market_prob({"floor_strike": 87, "cap_strike": None}, f),   # >=88
    ]
    assert sum(parts) == pytest.approx(1.0, abs=1e-9)


def test_no_strikes_returns_none():
    assert _market_prob({"floor_strike": None, "cap_strike": None}, 85.0) is None


def test_too_close_to_expiry_filter():
    from datetime import datetime, timezone
    from kalshi_bot.scanner import _too_close_to_expiry
    now = datetime(2026, 7, 7, 23, 0, tzinfo=timezone.utc)
    assert _too_close_to_expiry("2026-07-08T04:59:00Z", now)       # ~6h: skip
    assert not _too_close_to_expiry("2026-07-09T04:59:00Z", now)   # ~30h: keep
    assert _too_close_to_expiry(None, now)                          # missing: skip
