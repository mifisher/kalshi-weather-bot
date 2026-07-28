"""The decision layer: one structured Claude call per run.

Claude proposes trades; it never places them. Every proposal is validated by
risk.py before any order goes out, so the prompt states the limits for
context but nothing depends on Claude honoring them.
"""

import json
import re
from typing import Literal

import anthropic
from pydantic import BaseModel, Field, ValidationError

from .config import Limits, Settings

SYSTEM_PROMPT = """You are the decision layer of an automated Kalshi trading bot \
trading a small real-money bankroll. Your proposals are validated by a separate \
deterministic risk engine; propose only trades you genuinely believe are +EV.

Rules and context:
- Only limit orders. Prices are integer cents 1-99. Fees per fill are \
ceil(0.07 x count x P x (1-P)) rounded up to the next cent, so an edge must \
clear roughly 2 cents per contract at mid prices before it is real.
- Weather candidates include a model probability from NOAA forecasts \
(normal model, sigma ~3F). Trade these only when the edge after fees exceeds \
the stated minimum. Prefer them: they are the bot's most systematic strategy.
- Watch candidates have no model probability. Trade them only on clear, \
articulable mispricing: longshot bias (retail overpaying 3-10c tails) or a \
market that has not repriced on public information you are confident about. \
Size these smaller than weather trades.
- You may propose "sell" to close or reduce an existing position.
- Proposing zero trades is a good answer when no edge exists. Most runs \
should propose few or no trades.
- Never exceed the stated per-market and total exposure limits; the risk \
engine rejects violations and the rejection is journaled."""


class TradeDecision(BaseModel):
    ticker: str
    action: Literal["buy", "sell"]
    side: Literal["yes", "no"]
    price_cents: int = Field(ge=1, le=99)
    count: int = Field(ge=1, le=1000)
    confidence: float = Field(ge=0.0, le=1.0)
    thesis: str


class DecisionBatch(BaseModel):
    decisions: list[TradeDecision]
    notes: str = Field(description="Overall reasoning for this run, including why candidates were passed on")


def _fmt_candidate(c: dict) -> str:
    line = (f"- [{c['kind']}] {c['ticker']} \"{c['title']}\" "
            f"yes {c['yes_bid']}/{c['yes_ask']} no {c['no_bid']}/{c['no_ask']} "
            f"vol={c['volume']} closes={c['close_time']}")
    if c.get("model_prob") is not None:
        line += (f" | model P(yes)={c['model_prob']:.2f} "
                 f"(forecast high {c.get('forecast_high')}F) "
                 f"edge_yes={c['edge_yes_cents']}c edge_no={c['edge_no_cents']}c")
    return line


def build_prompt(equity_cents: int, positions: list[dict],
                 candidates: list[dict], limits: Limits) -> str:
    pos_lines = [
        f"- {p.get('ticker')}: position={p.get('position')} "
        f"exposure={p.get('market_exposure')}c realized_pnl={p.get('realized_pnl')}c"
        for p in positions
    ] or ["(none)"]
    cand_lines = [_fmt_candidate(c) for c in candidates] or ["(none)"]
    return f"""Current equity: {equity_cents} cents.

Hard limits (enforced in code): max {limits.max_market_frac:.0%} of equity per \
market, max {limits.max_deployed_frac:.0%} deployed in total, minimum edge \
{limits.min_edge_cents_per_contract}c per contract after fees on model trades.

Open positions:
{chr(10).join(pos_lines)}

Candidates:
{chr(10).join(cand_lines)}

Propose the trades (possibly none) for this run."""


def make_decider_client(settings: Settings) -> anthropic.Anthropic:
    kwargs = {"api_key": settings.require_decider_key()}
    if settings.decider_base_url:
        kwargs["base_url"] = settings.decider_base_url
    return anthropic.Anthropic(**kwargs)


JSON_INSTRUCTION = """

Respond with ONLY a JSON object (no markdown fences, no prose) matching:
{"decisions": [{"ticker": str, "action": "buy"|"sell", "side": "yes"|"no",
"price_cents": int 1-99, "count": int 1-1000, "confidence": float 0-1,
"thesis": str}], "notes": str}"""


def _extract_json(text: str) -> str:
    """Pull the outermost JSON object out of a possibly chatty response."""
    text = re.sub(r"^```(json)?|```$", "", text.strip(), flags=re.MULTILINE).strip()
    start, end = text.find("{"), text.rfind("}")
    if start == -1 or end <= start:
        raise ValueError(f"no JSON object in decider response: {text[:200]!r}")
    return text[start:end + 1]


def _decide_json_text(client: anthropic.Anthropic, model: str, prompt: str) -> DecisionBatch:
    """Fallback for providers without Anthropic structured outputs (e.g. Moonshot):
    ask for bare JSON, validate through the same pydantic schema, one retry."""
    last_err: Exception | None = None
    for _ in range(2):
        response = client.messages.create(
            model=model,
            max_tokens=16000,
            system=SYSTEM_PROMPT + JSON_INSTRUCTION,
            messages=[{"role": "user", "content": prompt}],
        )
        text = "".join(b.text for b in response.content if b.type == "text")
        try:
            return DecisionBatch.model_validate(json.loads(_extract_json(text)))
        except (ValueError, ValidationError) as e:
            last_err = e
    raise RuntimeError(f"decider returned unparseable output twice: {last_err}")


def decide(client: anthropic.Anthropic, prompt: str,
           provider: str = "anthropic", model: str = "claude-opus-4-8") -> DecisionBatch:
    if provider == "anthropic":
        response = client.messages.parse(
            model=model,
            max_tokens=16000,
            system=SYSTEM_PROMPT,
            messages=[{"role": "user", "content": prompt}],
            output_format=DecisionBatch,
        )
        return response.parsed_output
    return _decide_json_text(client, model, prompt)
