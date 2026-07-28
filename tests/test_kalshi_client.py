from unittest.mock import MagicMock

import pytest
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import padding, rsa

from kalshi_bot.config import DEMO_BASE_URL
from kalshi_bot.domain import ExchangeFill, ExchangeOrder, ExchangeSettlement
from kalshi_bot.kalshi_client import KalshiAPIError, KalshiClient


@pytest.fixture(scope="module")
def keypair():
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    pem = key.private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption(),
    )
    return key, pem


@pytest.fixture
def client(keypair):
    _, pem = keypair
    return KalshiClient(DEMO_BASE_URL, "/trade-api/v2", "kid-1", pem)


def test_signature_verifies_with_public_key(keypair, client):
    key, _ = keypair
    sig_b64 = client._sign("1700000000000", "GET", "/trade-api/v2/markets")
    import base64
    key.public_key().verify(
        base64.b64decode(sig_b64),
        b"1700000000000GET/trade-api/v2/markets",
        padding.PSS(mgf=padding.MGF1(hashes.SHA256()),
                    salt_length=padding.PSS.DIGEST_LENGTH),
        hashes.SHA256(),
    )  # raises InvalidSignature on failure


def _mock_response(status=200, payload=None):
    resp = MagicMock()
    resp.status_code = status
    resp.json.return_value = payload or {}
    resp.text = "err-body"
    return resp


CURRENT_POSITION = {
    "ticker": "KXHIGHNY-26JUL11-T88",
    "position_fp": "-50.00",
    "market_exposure_dollars": "21.330000",
    "realized_pnl_dollars": "0.000000",
    "fees_paid_dollars": "0.000000",
}

CURRENT_ORDER = {
    "order_id": "order-1",
    "client_order_id": "client-1",
    "ticker": "KXHIGHNY-26JUL11-T88",
    "side": "yes",
    "action": "buy",
    "book_side": "bid",
    "status": "resting",
    "yes_price_dollars": "0.500000",
    "no_price_dollars": "0.500000",
    "fill_count_fp": "0.00",
    "remaining_count_fp": "1.00",
    "initial_count_fp": "1.00",
    "taker_fill_cost_dollars": "0.000000",
    "maker_fill_cost_dollars": "0.000000",
    "taker_fees_dollars": "0.000000",
    "maker_fees_dollars": "0.000000",
    "created_time": "2026-07-11T01:02:03Z",
    "last_update_time": "2026-07-11T01:02:03Z",
}

CURRENT_FILL = {
    "fill_id": "fill-1",
    "order_id": "order-1",
    "ticker": "KXHIGHNY-26JUL11-T88",
    "side": "yes",
    "action": "buy",
    "book_side": "bid",
    "count_fp": "1.00",
    "yes_price_dollars": "0.500000",
    "no_price_dollars": "0.500000",
    "is_taker": False,
    "fee_cost": "0.000000",
    "created_time": "2026-07-11T01:02:03Z",
}

CURRENT_SETTLEMENT = {
    "ticker": "KXHIGHNY-26JUL10-T87",
    "market_result": "yes",
    "yes_count_fp": "1.00",
    "yes_total_cost_dollars": "0.500000",
    "no_count_fp": "0.00",
    "no_total_cost_dollars": "0.000000",
    "revenue": 100,
    "fee_cost": "0.000000",
    "value": 100,
    "settled_time": "2026-07-11T01:02:03Z",
}


def test_get_markets_url_headers_and_unsigned_query(client):
    client.session.request = MagicMock(
        return_value=_mock_response(payload={"markets": [{"ticker": "T1"}]}))
    signed = {}
    orig_sign = client._sign
    client._sign = lambda ts, m, p: signed.setdefault("path", p) or orig_sign(ts, m, p)

    markets = client.get_markets(status="open", series_ticker="KXHIGHNY")

    assert markets == [{"ticker": "T1"}]
    call = client.session.request.call_args
    assert call.args[0] == "GET"
    assert call.args[1] == f"{DEMO_BASE_URL}/trade-api/v2/markets"
    assert call.kwargs["params"] == {"status": "open", "series_ticker": "KXHIGHNY"}
    assert signed["path"] == "/trade-api/v2/markets"  # query not in signed path
    headers = call.kwargs["headers"]
    assert headers["KALSHI-ACCESS-KEY"] == "kid-1"
    assert headers["KALSHI-ACCESS-TIMESTAMP"].isdigit()
    assert headers["KALSHI-ACCESS-SIGNATURE"]


def test_create_order_buy_yes_is_bid_at_price(client):
    client.session.request = MagicMock(
        return_value=_mock_response(payload={"order_id": "o1", "remaining_count": "10.00"}))
    order = client.create_order("KXHIGHNY-26JUL08-B85", "buy", "yes", 10, 42,
                                client_order_id="cid-1")
    call = client.session.request.call_args
    assert call.args[1].endswith("/trade-api/v2/portfolio/events/orders")
    body = call.kwargs["json"]
    assert body == {
        "ticker": "KXHIGHNY-26JUL08-B85", "side": "bid", "count": "10.00",
        "price": "0.4200", "time_in_force": "good_till_canceled",
        "self_trade_prevention_type": "taker_at_cross", "client_order_id": "cid-1",
    }
    assert order["order_id"] == "o1"


def test_create_order_buy_no_is_ask_at_complement(client):
    client.session.request = MagicMock(return_value=_mock_response(payload={}))
    client.create_order("T", "buy", "no", 1, 7)
    body = client.session.request.call_args.kwargs["json"]
    assert body["side"] == "ask"
    assert body["price"] == "0.9300"  # buying NO at 7c == asking YES at 93c
    assert body["client_order_id"]  # auto-generated


def test_create_order_sell_mappings(client):
    client.session.request = MagicMock(return_value=_mock_response(payload={}))
    client.create_order("T", "sell", "yes", 2, 60)
    assert client.session.request.call_args.kwargs["json"]["side"] == "ask"
    assert client.session.request.call_args.kwargs["json"]["price"] == "0.6000"
    client.create_order("T", "sell", "no", 2, 30)
    assert client.session.request.call_args.kwargs["json"]["side"] == "bid"
    assert client.session.request.call_args.kwargs["json"]["price"] == "0.7000"


def test_cancel_order_uses_v2_path(client):
    client.session.request = MagicMock(return_value=_mock_response(payload={}))
    client.cancel_order("o-1")
    assert client.session.request.call_args.args[1].endswith(
        "/portfolio/events/orders/o-1")


def test_get_portfolio_state_uses_balance_and_current_v2_positions(client):
    client.session.request = MagicMock(side_effect=[
        _mock_response(payload={"balance": 95_347, "portfolio_value": 2_133}),
        _mock_response(payload={"market_positions": [CURRENT_POSITION]}),
    ])

    state = client.get_portfolio_state()

    assert state.available_balance_microcents == 953_470_000
    assert state.reported_position_value_microcents == 21_330_000
    assert state.positions[0].signed_contract_hundredths == -5_000


def test_get_v2_lifecycle_records_and_orderbook(client):
    client.session.request = MagicMock(side_effect=[
        _mock_response(payload={"order": CURRENT_ORDER}),
        _mock_response(payload={"fills": [CURRENT_FILL]}),
        _mock_response(payload={"settlements": [CURRENT_SETTLEMENT]}),
        _mock_response(payload={"orderbook": {"yes": [["0.500000", "1.00"]], "no": []}}),
    ])

    order = client.get_order("order-1")
    fills = client.get_fills()
    settlements = client.get_settlements()
    orderbook = client.get_orderbook("KXHIGHNY-26JUL11-T88", depth=2)

    assert isinstance(order, ExchangeOrder)
    assert isinstance(fills[0], ExchangeFill)
    assert isinstance(settlements[0], ExchangeSettlement)
    assert orderbook == {"yes": [(500_000, 100)], "no": []}
    calls = client.session.request.call_args_list
    assert calls[0].args[1].endswith("/portfolio/orders/order-1")
    assert calls[1].args[1].endswith("/portfolio/fills")
    assert calls[2].args[1].endswith("/portfolio/settlements")
    assert calls[3].args[1].endswith("/markets/KXHIGHNY-26JUL11-T88/orderbook")
    assert calls[3].kwargs["params"] == {"depth": 2}


def test_create_passive_order_uses_safe_v2_write_shape(client):
    client.session.request = MagicMock(
        return_value=_mock_response(payload={"order": CURRENT_ORDER}))

    order = client.create_passive_order(
        intent="buy_no",
        ticker="KXHIGHNY-26JUL11-T88",
        count_hundredths=100,
        limit_price_microcents=500_000,
        client_order_id="test-order",
        reduce_only=True,
    )

    body = client.session.request.call_args.kwargs["json"]
    assert body == {
        "ticker": "KXHIGHNY-26JUL11-T88",
        "client_order_id": "test-order",
        "side": "ask",
        "count": "1.00",
        "price": "0.5000",
        "time_in_force": "good_till_canceled",
        "post_only": True,
        "cancel_order_on_pause": True,
        "reduce_only": True,
        "self_trade_prevention_type": "taker_at_cross",
    }
    assert isinstance(order, ExchangeOrder)


@pytest.mark.parametrize(
    ("intent", "expected_side", "expected_price", "reduce_only"),
    [
        ("buy_yes", "bid", "0.4300", False),
        ("buy_no", "ask", "0.5700", False),
        ("reduce_yes", "ask", "0.4300", True),
        ("reduce_no", "bid", "0.5700", True),
    ],
)
def test_create_passive_order_maps_all_signed_intents_at_asymmetric_prices(
    client, intent, expected_side, expected_price, reduce_only
):
    client.session.request = MagicMock(
        return_value=_mock_response(payload={"order": CURRENT_ORDER})
    )

    client.create_passive_order(
        intent=intent,
        ticker="KXHIGHNY-26JUL11-T88",
        count_hundredths=100,
        limit_price_microcents=430_000,
        client_order_id="test-order",
        reduce_only=reduce_only,
    )

    body = client.session.request.call_args.kwargs["json"]
    assert body["side"] == expected_side
    assert body["price"] == expected_price
    assert body["count"] == "1.00"
    assert body["post_only"] is True
    assert body["reduce_only"] is reduce_only


@pytest.mark.parametrize("method,path", [
    ("POST", "/portfolio/events/orders"),
    ("DELETE", "/portfolio/events/orders/order-1"),
])
def test_writes_refuse_non_demo_client(client, method, path):
    client.base_url = "https://api.elections.kalshi.com"
    client.session.request = MagicMock()

    with pytest.raises(RuntimeError, match="demo"):
        client._request(method, path)
    client.session.request.assert_not_called()


def test_create_passive_order_refuses_non_demo_client(client):
    client.base_url = "https://api.elections.kalshi.com"

    with pytest.raises(RuntimeError, match="demo"):
        client.create_passive_order(
            intent="buy_yes",
            ticker="KXHIGHNY-26JUL11-T88",
            count_hundredths=100,
            limit_price_microcents=500_000,
            client_order_id="test-order",
            reduce_only=False,
        )


def test_error_raises_with_status_and_body(client):
    client.session.request = MagicMock(return_value=_mock_response(status=401))
    with pytest.raises(KalshiAPIError, match="401") as e:
        client.get_balance()
    assert e.value.body == "err-body"
