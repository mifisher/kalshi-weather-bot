from kalshi_bot.fees import expected_edge_cents, fee_cents


def test_fee_at_midpoint_single_contract():
    assert fee_cents(50, 1) == 2  # 1.75 cents rounds up


def test_fee_at_midpoint_hundred_contracts():
    assert fee_cents(50, 100) == 175


def test_fee_cheap_contract():
    assert fee_cents(5, 100) == 34  # ceil(33.25)


def test_fee_expensive_contract():
    assert fee_cents(99, 1) == 1  # ceil(0.0693)


def test_expected_edge_positive():
    # 60% true prob, buy at 50c: EV 60 - 50 - fee(2) = 8
    assert expected_edge_cents(0.60, 50, 1) == 8


def test_expected_edge_negative_when_no_edge():
    assert expected_edge_cents(0.50, 50, 1) < 0
