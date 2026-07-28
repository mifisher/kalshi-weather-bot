import json
from unittest.mock import MagicMock, patch

import pytest

from kalshi_bot.config import Settings
from kalshi_bot.decide import decide, make_decider_client

BATCH_JSON = {"decisions": [{"ticker": "T1", "action": "buy", "side": "no",
                             "price_cents": 70, "count": 3, "confidence": 0.6,
                             "thesis": "edge"}], "notes": "one trade"}


def _settings(tmp_path, provider, key="mk-1"):
    key_file = tmp_path / "key.pem"
    key_file.write_text("dummy")
    from kalshi_bot.config import DECIDER_PROVIDERS
    pconf = DECIDER_PROVIDERS[provider]
    return Settings(env="demo", base_url="x", prefix="/p", key_id="k",
                    private_key_path=key_file, home=tmp_path,
                    decider_provider=provider, decider_model=pconf["default_model"],
                    decider_base_url=pconf["base_url"], decider_api_key=key)


def _text_response(text):
    block = MagicMock()
    block.type = "text"
    block.text = text
    resp = MagicMock()
    resp.content = [block]
    return resp


@patch("kalshi_bot.decide.anthropic.Anthropic")
def test_moonshot_client_uses_compat_base_url(mock_cls, tmp_path):
    make_decider_client(_settings(tmp_path, "moonshot"))
    assert mock_cls.call_args.kwargs == {
        "api_key": "mk-1", "base_url": "https://api.moonshot.ai/anthropic"}


@patch("kalshi_bot.decide.anthropic.Anthropic")
def test_anthropic_client_has_no_base_url_override(mock_cls, tmp_path):
    make_decider_client(_settings(tmp_path, "anthropic"))
    assert mock_cls.call_args.kwargs == {"api_key": "mk-1"}


def test_missing_key_raises_with_provider_var(tmp_path):
    s = _settings(tmp_path, "moonshot", key=None)
    with pytest.raises(RuntimeError, match="MOONSHOT_API_KEY"):
        make_decider_client(s)


def test_moonshot_path_parses_bare_json():
    client = MagicMock()
    client.messages.create.return_value = _text_response(json.dumps(BATCH_JSON))
    batch = decide(client, "p", provider="moonshot", model="kimi-k2.6")
    assert batch.decisions[0].ticker == "T1"
    client.messages.parse.assert_not_called()
    assert client.messages.create.call_args.kwargs["model"] == "kimi-k2.6"


def test_moonshot_path_strips_fences_and_prose():
    client = MagicMock()
    client.messages.create.return_value = _text_response(
        "Here you go:\n```json\n" + json.dumps(BATCH_JSON) + "\n```")
    batch = decide(client, "p", provider="moonshot")
    assert batch.notes == "one trade"


def test_moonshot_retries_once_then_raises():
    client = MagicMock()
    client.messages.create.side_effect = [
        _text_response("not json"), _text_response("still not json")]
    with pytest.raises(RuntimeError, match="unparseable"):
        decide(client, "p", provider="moonshot")
    assert client.messages.create.call_count == 2


def test_moonshot_invalid_schema_retries_then_succeeds():
    bad = {"decisions": [{**BATCH_JSON["decisions"][0], "price_cents": 500}],
           "notes": "bad"}
    client = MagicMock()
    client.messages.create.side_effect = [
        _text_response(json.dumps(bad)), _text_response(json.dumps(BATCH_JSON))]
    batch = decide(client, "p", provider="moonshot")
    assert batch.decisions[0].price_cents == 70
