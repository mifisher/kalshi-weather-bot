from dataclasses import replace

import pytest

from kalshi_bot.config import Limits, Settings


def _env(monkeypatch, tmp_path, **overrides):
    key = tmp_path / "key.pem"
    key.write_text("dummy")
    vals = {
        "KALSHI_ENV": "demo",
        "KALSHI_API_KEY_ID": "kid-123",
        "KALSHI_PRIVATE_KEY_PATH": str(key),
        "BOT_MODE": "collector",
        "ALLOW_DEMO_ORDERS": None,
        "ANTHROPIC_API_KEY": "sk-ant-test",
    }
    vals.update(overrides)
    for k, v in vals.items():
        if v is None:
            monkeypatch.delenv(k, raising=False)
        else:
            monkeypatch.setenv(k, v)


def _set_demo_env(monkeypatch, tmp_path, **overrides):
    _env(monkeypatch, tmp_path, **overrides)


def test_demo_env_maps_to_demo_url(monkeypatch, tmp_path):
    _env(monkeypatch, tmp_path)
    s = Settings.load(home=tmp_path)
    assert s.base_url == "https://external-api.demo.kalshi.co"
    assert s.prefix == "/trade-api/v2"
    assert s.key_id == "kid-123"
    assert s.mode == "collector"


def test_settings_refuse_any_non_demo_environment(monkeypatch, tmp_path):
    monkeypatch.setenv("KALSHI_ENV", "prod")
    monkeypatch.setenv("KALSHI_API_KEY_ID", "key")
    monkeypatch.setenv("KALSHI_PRIVATE_KEY_PATH", str(tmp_path / "key.pem"))
    with pytest.raises(RuntimeError, match="demo-only"):
        Settings.load(tmp_path)


def test_demo_order_mode_requires_explicit_opt_in(monkeypatch, tmp_path):
    _set_demo_env(monkeypatch, tmp_path)
    monkeypatch.setenv("BOT_MODE", "demo_order")
    with pytest.raises(RuntimeError, match="ALLOW_DEMO_ORDERS=true"):
        Settings.load(tmp_path)


def test_require_demo_write_allows_approved_demo_endpoint(monkeypatch, tmp_path):
    _set_demo_env(monkeypatch, tmp_path)
    Settings.load(tmp_path).require_demo_write()


def test_require_demo_write_refuses_unapproved_endpoint(monkeypatch, tmp_path):
    _set_demo_env(monkeypatch, tmp_path)
    settings = replace(Settings.load(tmp_path), base_url="https://example.invalid")
    with pytest.raises(RuntimeError, match="approved Kalshi demo endpoint"):
        settings.require_demo_write()


def test_missing_key_id_raises(monkeypatch, tmp_path):
    _env(monkeypatch, tmp_path, KALSHI_API_KEY_ID=None)
    with pytest.raises(RuntimeError, match="KALSHI_API_KEY_ID"):
        Settings.load(home=tmp_path)


def test_default_provider_is_anthropic(monkeypatch, tmp_path):
    _env(monkeypatch, tmp_path)
    monkeypatch.delenv("DECIDER_PROVIDER", raising=False)
    s = Settings.load(home=tmp_path)
    assert s.decider_provider == "anthropic"
    assert s.decider_model == "claude-opus-4-8"
    assert s.decider_base_url is None
    assert s.decider_api_key == "sk-ant-test"


def test_moonshot_provider(monkeypatch, tmp_path):
    _env(monkeypatch, tmp_path, DECIDER_PROVIDER="moonshot",
         MOONSHOT_API_KEY="mk-test")
    s = Settings.load(home=tmp_path)
    assert s.decider_model == "kimi-k2.6"
    assert s.decider_base_url == "https://api.moonshot.ai/anthropic"
    assert s.decider_api_key == "mk-test"


def test_decider_model_override(monkeypatch, tmp_path):
    _env(monkeypatch, tmp_path, DECIDER_PROVIDER="moonshot",
         MOONSHOT_API_KEY="mk", DECIDER_MODEL="kimi-k2-turbo-preview")
    assert Settings.load(home=tmp_path).decider_model == "kimi-k2-turbo-preview"


def test_missing_decider_key_only_fails_on_require(monkeypatch, tmp_path):
    _env(monkeypatch, tmp_path, ANTHROPIC_API_KEY=None)
    s = Settings.load(home=tmp_path)  # loads fine — smoke tests/reports don't need it
    with pytest.raises(RuntimeError, match="ANTHROPIC_API_KEY"):
        s.require_decider_key()


def test_default_limits():
    lim = Limits()
    assert lim.max_market_frac == 0.10
    assert lim.max_deployed_frac == 0.50
    assert lim.daily_loss_frac == 0.10
    assert lim.max_drawdown_frac == 0.30
    assert lim.min_edge_cents_per_contract == 3
