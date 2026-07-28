"""Thin authenticated client for the Kalshi trade API.

Auth: each request is signed with RSA-PSS/SHA-256 over
``f"{timestamp_ms}{METHOD}{path}"`` where path includes the /trade-api/v2
prefix and excludes the query string.
"""

import base64
import time
import uuid
from typing import Literal

import requests
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import padding

from .config import DEMO_BASE_URL
from .domain import (
    ExchangeFill,
    ExchangeOrder,
    ExchangeSettlement,
    PortfolioState,
    dollars_to_microcents,
    fp_to_hundredths,
)


EconomicIntent = Literal["buy_yes", "buy_no", "reduce_yes", "reduce_no"]


class KalshiAPIError(RuntimeError):
    def __init__(self, status_code: int, body: str):
        super().__init__(f"Kalshi API error {status_code}: {body}")
        self.status_code = status_code
        self.body = body


class KalshiClient:
    def __init__(self, base_url: str, prefix: str, key_id: str, private_key_pem: bytes,
                 session: requests.Session | None = None):
        self.base_url = base_url.rstrip("/")
        self.prefix = prefix
        self.key_id = key_id
        self._key = serialization.load_pem_private_key(private_key_pem, password=None)
        self.session = session or requests.Session()

    def _sign(self, ts_ms: str, method: str, path: str) -> str:
        message = f"{ts_ms}{method}{path}".encode()
        signature = self._key.sign(
            message,
            padding.PSS(mgf=padding.MGF1(hashes.SHA256()),
                        salt_length=padding.PSS.DIGEST_LENGTH),
            hashes.SHA256(),
        )
        return base64.b64encode(signature).decode()

    def _request(self, method: str, path: str, params: dict | None = None,
                 body: dict | None = None) -> dict:
        if method in {"POST", "DELETE"}:
            self._require_demo_write()
        full_path = self.prefix + path
        ts_ms = str(int(time.time() * 1000))
        headers = {
            "KALSHI-ACCESS-KEY": self.key_id,
            "KALSHI-ACCESS-TIMESTAMP": ts_ms,
            "KALSHI-ACCESS-SIGNATURE": self._sign(ts_ms, method, full_path),
            "Content-Type": "application/json",
        }
        resp = self.session.request(method, self.base_url + full_path,
                                    params=params, json=body, headers=headers,
                                    timeout=30)
        if not 200 <= resp.status_code < 300:
            raise KalshiAPIError(resp.status_code, resp.text)
        return resp.json()

    def _require_demo_write(self) -> None:
        if self.base_url != DEMO_BASE_URL:
            raise RuntimeError("Refusing write outside approved Kalshi demo endpoint")

    # -- markets ------------------------------------------------------------
    def get_markets(self, **params) -> list[dict]:
        return self._request("GET", "/markets", params=params).get("markets", [])

    def get_market(self, ticker: str) -> dict:
        return self._request("GET", f"/markets/{ticker}")["market"]

    # -- portfolio ----------------------------------------------------------
    def get_balance(self) -> int:
        """Available balance in cents."""
        return self._request("GET", "/portfolio/balance")["balance"]

    def get_positions(self) -> list[dict]:
        return self._request("GET", "/portfolio/positions").get("market_positions", [])

    def get_resting_orders(self) -> list[dict]:
        return self._request("GET", "/portfolio/orders",
                             params={"status": "resting"}).get("orders", [])

    def get_portfolio_state(self) -> PortfolioState:
        balance = self._request("GET", "/portfolio/balance")
        positions = self._request("GET", "/portfolio/positions").get(
            "market_positions", []
        )
        return PortfolioState.from_api(balance, positions)

    def get_order(self, order_id: str) -> ExchangeOrder:
        return ExchangeOrder.from_api(
            self._request("GET", f"/portfolio/orders/{order_id}")["order"]
        )

    def get_fills(self) -> list[ExchangeFill]:
        return [ExchangeFill.from_api(fill) for fill in self._request(
            "GET", "/portfolio/fills"
        ).get("fills", [])]

    def get_settlements(self) -> list[ExchangeSettlement]:
        return [ExchangeSettlement.from_api(settlement) for settlement in self._request(
            "GET", "/portfolio/settlements"
        ).get("settlements", [])]

    def get_orderbook(self, ticker: str, depth: int = 1) -> dict[str, list[tuple[int, int]]]:
        raw_book = self._request(
            "GET", f"/markets/{ticker}/orderbook", params={"depth": depth}
        ).get("orderbook", {})
        return {
            side: [
                (dollars_to_microcents(price), fp_to_hundredths(count))
                for price, count in levels
            ]
            for side, levels in raw_book.items()
        }

    @staticmethod
    def _to_v2_side(action: str, side: str, price_cents: int) -> tuple[str, int]:
        """Map (action, yes/no side, price) to the V2 single-book order.

        The V2 book is quoted in YES terms: a bid buys YES exposure, an ask
        takes the NO side (or sells held YES). Buying NO at P == asking YES
        at 100-P.
        """
        if (action, side) == ("buy", "yes"):
            return "bid", price_cents
        if (action, side) == ("buy", "no"):
            return "ask", 100 - price_cents
        if (action, side) == ("sell", "yes"):
            return "ask", price_cents
        if (action, side) == ("sell", "no"):
            return "bid", 100 - price_cents
        raise ValueError(f"unsupported order {action}/{side}")

    def create_order(self, ticker: str, action: str, side: str, count: int,
                     price_cents: int, client_order_id: str | None = None) -> dict:
        v2_side, yes_price_cents = self._to_v2_side(action, side, price_cents)
        body = {
            "ticker": ticker,
            "side": v2_side,                       # "bid" | "ask" in YES terms
            "count": f"{count}.00",                # fixed-point contract count
            "price": f"{yes_price_cents / 100:.4f}",  # fixed-point dollars
            "time_in_force": "good_till_canceled",
            "self_trade_prevention_type": "taker_at_cross",
            "client_order_id": client_order_id or uuid.uuid4().hex,
        }
        return self._request("POST", "/portfolio/events/orders", body=body)

    def create_passive_order(
        self,
        intent: EconomicIntent,
        ticker: str,
        count_hundredths: int,
        limit_price_microcents: int,
        client_order_id: str,
        reduce_only: bool,
    ) -> ExchangeOrder:
        self._require_demo_write()
        book_side, yes_price_microcents = self._passive_order_terms(
            intent, limit_price_microcents
        )
        body = {
            "ticker": ticker,
            "client_order_id": client_order_id,
            "side": book_side,
            "count": f"{count_hundredths / 100:.2f}",
            "price": f"{yes_price_microcents / 1_000_000:.4f}",
            "time_in_force": "good_till_canceled",
            "post_only": True,
            "cancel_order_on_pause": True,
            "reduce_only": reduce_only,
            "self_trade_prevention_type": "taker_at_cross",
        }
        response = self._request("POST", "/portfolio/events/orders", body=body)
        return ExchangeOrder.from_api(response["order"])

    @staticmethod
    def _passive_order_terms(intent: EconomicIntent, price_microcents: int) -> tuple[str, int]:
        if intent == "buy_yes":
            return "bid", price_microcents
        if intent == "buy_no":
            return "ask", 1_000_000 - price_microcents
        if intent == "reduce_yes":
            return "ask", price_microcents
        if intent == "reduce_no":
            return "bid", 1_000_000 - price_microcents
        raise ValueError(f"unsupported economic intent: {intent}")

    def cancel_order(self, order_id: str) -> dict:
        return self._request("DELETE", f"/portfolio/events/orders/{order_id}")
