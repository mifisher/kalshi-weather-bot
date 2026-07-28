from unittest.mock import MagicMock

import pytest
from pydantic import ValidationError

from kalshi_bot.config import Limits
from kalshi_bot.decide import DecisionBatch, TradeDecision, build_prompt, decide


def test_prompt_includes_equity_limits_positions_candidates():
    candidates = [{
        "kind": "weather", "ticker": "KXHIGHNY-B8485", "title": "NYC high 84-85",
        "yes_bid": 28, "yes_ask": 30, "no_bid": 70, "no_ask": 72, "volume": 500,
        "close_time": "2026-07-08T02:00:00Z", "model_prob": 0.31,
        "forecast_high": 85.0, "edge_yes_cents": 0, "edge_no_cents": -4,
    }]
    positions = [{"ticker": "KXFED-26JUL", "position": 10,
                  "market_exposure": 400, "realized_pnl": 0}]
    p = build_prompt(10000, positions, candidates, Limits())
    assert "10000 cents" in p
    assert "10% of equity per market" in p
    assert "50% deployed" in p
    assert "KXHIGHNY-B8485" in p and "model P(yes)=0.31" in p
    assert "KXFED-26JUL" in p


def test_prompt_handles_empty_lists():
    p = build_prompt(10000, [], [], Limits())
    assert "(none)" in p


def test_decide_returns_parsed_batch():
    batch = DecisionBatch(decisions=[TradeDecision(
        ticker="T1", action="buy", side="no", price_cents=70, count=5,
        confidence=0.65, thesis="model says 0.31 yes")], notes="one edge")
    client = MagicMock()
    client.messages.parse.return_value = MagicMock(parsed_output=batch)
    out = decide(client, "prompt")
    assert out is batch
    kwargs = client.messages.parse.call_args.kwargs
    assert kwargs["model"] == "claude-opus-4-8"
    assert kwargs["output_format"] is DecisionBatch


@pytest.mark.parametrize("field,value", [
    ("price_cents", 0), ("price_cents", 100),
    ("count", 0), ("count", 1001),
    ("confidence", 1.5), ("action", "hold"),
])
def test_decision_validation_rejects_out_of_range(field, value):
    good = dict(ticker="T", action="buy", side="yes", price_cents=50,
                count=1, confidence=0.5, thesis="t")
    good[field] = value
    with pytest.raises(ValidationError):
        TradeDecision(**good)
