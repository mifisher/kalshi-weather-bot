"""Environment settings and hard risk limits.

The Limits values are the guardrails from the design doc
(wiki/Trading Bot/PLAN.md in the knowledge base). The decision layer
never sees or sets these — they are enforced in code by risk.py.
"""

import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Literal

from dotenv import load_dotenv

DEMO_BASE_URL = "https://external-api.demo.kalshi.co"
PREFIX = "/trade-api/v2"
RunMode = Literal["collector", "demo_order"]

# Non-weather market series Claude is allowed to look at (judgment trades).
DEFAULT_WATCH_SERIES = ["KXFED", "KXCPI", "KXGOVSHUT"]


@dataclass(frozen=True)
class Limits:
    max_market_frac: float = 0.10
    max_deployed_frac: float = 0.50
    daily_loss_frac: float = 0.10
    max_drawdown_frac: float = 0.30
    min_edge_cents_per_contract: int = 3
    max_count: int = 1000


# Decision-layer providers. Moonshot exposes an Anthropic-compatible endpoint,
# so both use the anthropic SDK; they differ in base URL, model, and whether
# native structured outputs are available (see decide.py).
DECIDER_PROVIDERS = {
    "anthropic": {"base_url": None, "default_model": "claude-opus-4-8",
                  "key_var": "ANTHROPIC_API_KEY"},
    "moonshot": {"base_url": "https://api.moonshot.ai/anthropic",
                 "default_model": "kimi-k2.6",
                 "key_var": "MOONSHOT_API_KEY"},
}


@dataclass(frozen=True)
class Settings:
    env: Literal["demo"]
    base_url: str
    prefix: str
    key_id: str
    private_key_path: Path
    home: Path
    mode: RunMode = "collector"
    decider_provider: str = "anthropic"
    decider_model: str = "claude-opus-4-8"
    decider_base_url: str | None = None
    decider_api_key: str | None = None
    watch_series: list[str] = field(default_factory=lambda: list(DEFAULT_WATCH_SERIES))
    limits: Limits = field(default_factory=Limits)

    @classmethod
    def load(cls, home: Path | None = None) -> "Settings":
        home = home or Path(__file__).resolve().parents[2]
        load_dotenv(home / ".env")
        if os.environ.get("KALSHI_ENV", "demo") != "demo":
            raise RuntimeError("This rebuild is demo-only; KALSHI_ENV must be 'demo'")
        mode = os.environ.get("BOT_MODE", "collector")
        if mode not in {"collector", "demo_order"}:
            raise RuntimeError("BOT_MODE must be 'collector' or 'demo_order'")
        if mode == "demo_order" and os.environ.get("ALLOW_DEMO_ORDERS") != "true":
            raise RuntimeError("demo_order requires ALLOW_DEMO_ORDERS=true")
        required = ["KALSHI_API_KEY_ID", "KALSHI_PRIVATE_KEY_PATH"]
        missing = [k for k in required if not os.environ.get(k)]
        if missing:
            raise RuntimeError(f"Missing required environment variables: {', '.join(missing)}")

        provider = os.environ.get("DECIDER_PROVIDER", "anthropic")
        if provider not in DECIDER_PROVIDERS:
            raise RuntimeError(
                f"DECIDER_PROVIDER must be one of {list(DECIDER_PROVIDERS)}, got {provider!r}")
        pconf = DECIDER_PROVIDERS[provider]
        return cls(
            env="demo",
            base_url=DEMO_BASE_URL,
            prefix=PREFIX,
            key_id=os.environ["KALSHI_API_KEY_ID"],
            private_key_path=Path(os.environ["KALSHI_PRIVATE_KEY_PATH"]),
            home=home,
            mode=mode,
            decider_provider=provider,
            decider_model=os.environ.get("DECIDER_MODEL", pconf["default_model"]),
            decider_base_url=pconf["base_url"],
            decider_api_key=os.environ.get(pconf["key_var"]) or None,
        )

    def require_demo_write(self) -> None:
        if self.env != "demo" or self.base_url != DEMO_BASE_URL:
            raise RuntimeError("Refusing write outside approved Kalshi demo endpoint")

    def require_decider_key(self) -> str:
        """Decider key is only needed for trading runs, not smoke tests/reports."""
        if not self.decider_api_key:
            var = DECIDER_PROVIDERS[self.decider_provider]["key_var"]
            raise RuntimeError(f"{var} is required for DECIDER_PROVIDER={self.decider_provider}")
        return self.decider_api_key

    @property
    def halt_file(self) -> Path:
        return self.home / "HALT"

    @property
    def db_path(self) -> Path:
        return self.home / "journal.db"

    def private_key_pem(self) -> bytes:
        return self.private_key_path.read_bytes()
