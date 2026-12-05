import pytest
from fastapi import Response

from app import main
from app.api.auth import set_session_cookie
from app.core.config import Settings, get_settings
from app.core.limits import RateLimiter
from app.core.observability import cost_estimate
from app.core.security import create_access_token, decode_access_token
from app.services.personalization.service import build_progress


def test_rate_limiter_blocks_and_expires(monkeypatch) -> None:
    clock = iter([0.0, 0.1, 0.2, 61.0])
    monkeypatch.setattr("app.core.limits.time.monotonic", lambda: next(clock))
    limiter = RateLimiter(2, 60)
    assert limiter.allow("user")
    assert limiter.allow("user")
    assert not limiter.allow("user")
    assert limiter.allow("user")


def test_cost_estimate_has_transparent_components() -> None:
    estimate = cost_estimate(input_tokens=1000, output_tokens=500, tts_characters=100, stt_seconds=60)
    assert estimate["llm_usd"] > 0
    assert estimate["tts_usd"] > 0
    assert estimate["stt_usd"] > 0
    assert estimate["total_usd"] == round(sum(estimate[key] for key in ("llm_usd", "tts_usd", "stt_usd")), 6)


def test_personalization_selects_recurring_weakness() -> None:
    progress = build_progress(
        [{"created_at": "2026-01-01", "scores": {"fluency": 5.0, "grammar": 7.0}}],
        [{"created_at": "2026-01-02", "metrics": {"fluency": 5.5, "grammar": 7.0}}],
    )
    assert progress["recurring_weaknesses"] == ["fluency"]
    assert progress["recommended_next"]["skill"] == "fluency"
    assert progress["trends"]["fluency"]["change"] == 0.5


def test_production_config_rejects_default_secret(monkeypatch) -> None:
    monkeypatch.setenv("ENVIRONMENT", "production")
    monkeypatch.setenv("GEMINI_API_KEY", "test-provider-secret")
    monkeypatch.delenv("JWT_SECRET", raising=False)
    with pytest.raises(RuntimeError, match="JWT_SECRET"):
        get_settings()


def _production_environment(monkeypatch) -> None:
    monkeypatch.setenv("ENVIRONMENT", "production")
    monkeypatch.setenv("GEMINI_API_KEY", "test-provider-secret")
    monkeypatch.setenv("JWT_SECRET", "f4e2c81f4a719f4c977b0c4ef35bc1ac-secure")
    monkeypatch.setenv("CORS_ORIGINS", "https://app.example.com")
    monkeypatch.setenv("ALLOWED_HOSTS", "api.example.com")
    monkeypatch.setenv("SECURE_COOKIES", "true")
    monkeypatch.setenv("REQUIRE_WEBSOCKET_AUTH", "true")
    monkeypatch.setenv("DATABASE_URL", "postgresql+asyncpg://user:pass@db.example.com/app")
    monkeypatch.setenv("REDIS_URL", "rediss://redis.example.com:6379/0")


def test_production_config_requires_explicit_secure_settings(monkeypatch) -> None:
    _production_environment(monkeypatch)
    settings = get_settings()
    assert settings.environment == "production"
    assert settings.secure_cookies is True
    assert settings.require_websocket_auth is True
    assert settings.cors_origins == ("https://app.example.com",)
    assert settings.allowed_hosts == ("api.example.com",)


@pytest.mark.parametrize(
    ("variable", "value", "error"),
    [
        ("GEMINI_API_KEY", "", "GEMINI_API_KEY"),
        ("JWT_SECRET", "short", "JWT_SECRET"),
        ("SECURE_COOKIES", "false", "SECURE_COOKIES"),
        ("REQUIRE_WEBSOCKET_AUTH", "false", "REQUIRE_WEBSOCKET_AUTH"),
        ("CORS_ORIGINS", "http://app.example.com", "CORS_ORIGINS"),
        ("CORS_ORIGINS", "*", "CORS_ORIGINS"),
        ("ALLOWED_HOSTS", "*", "ALLOWED_HOSTS"),
        ("DATABASE_URL", "sqlite:///prod.db", "DATABASE_URL"),
        ("REDIS_URL", "", "REDIS_URL"),
        ("REDIS_URL", "redis://redis.example.com:6379/0", "REDIS_URL"),
    ],
)
def test_production_config_rejects_insecure_values(monkeypatch, variable, value, error) -> None:
    _production_environment(monkeypatch)
    if value:
        monkeypatch.setenv(variable, value)
    else:
        monkeypatch.delenv(variable, raising=False)
    with pytest.raises(RuntimeError, match=error):
        get_settings()


def test_development_keeps_local_defaults(monkeypatch) -> None:
    monkeypatch.setenv("ENVIRONMENT", "development")
    monkeypatch.delenv("JWT_SECRET", raising=False)
    monkeypatch.delenv("SECURE_COOKIES", raising=False)
    monkeypatch.delenv("REQUIRE_WEBSOCKET_AUTH", raising=False)
    settings = get_settings()
    assert settings.secure_cookies is False
    assert settings.require_websocket_auth is False


def test_session_cookie_remains_http_only_lax_and_secure_in_production() -> None:
    response = Response()
    set_session_cookie(response, "signed-token", secure=True)
    cookie = response.headers["set-cookie"].lower()
    assert "httponly" in cookie
    assert "secure" in cookie
    assert "samesite=lax" in cookie


def test_production_websockets_reject_unconfigured_browser_origins(monkeypatch) -> None:
    monkeypatch.setattr(
        main,
        "settings",
        Settings(environment="production", cors_origins=("https://app.example.com",)),
    )
    assert main._websocket_origin_allowed("https://app.example.com")
    assert not main._websocket_origin_allowed("https://attacker.example")
    assert main._websocket_origin_allowed(None)


def test_audio_transport_mode_defaults_to_incremental_and_accepts_buffered(monkeypatch) -> None:
    monkeypatch.delenv("AUDIO_TRANSPORT_MODE", raising=False)
    assert get_settings().audio_transport_mode == "incremental"
    monkeypatch.setenv("AUDIO_TRANSPORT_MODE", "buffered")
    assert get_settings().audio_transport_mode == "buffered"
    monkeypatch.setenv("AUDIO_TRANSPORT_MODE", "invalid")
    assert get_settings().audio_transport_mode == "incremental"


def test_access_tokens_round_trip() -> None:
    settings = get_settings()
    token = create_access_token("user-id", settings)
    assert decode_access_token(token, settings) == "user-id"
