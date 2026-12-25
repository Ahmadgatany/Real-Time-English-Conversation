import os
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlparse

from dotenv import load_dotenv


# Load the backend's local settings regardless of the process working directory.
# Existing process environment variables keep precedence over values in the file.
load_dotenv(Path(__file__).resolve().parents[2] / ".env")


@dataclass(frozen=True)
class Settings:
    gemini_api_key: str = ""
    gemini_model: str = "gemini-3.6-flash"
    gemini_tts_model: str = "gemini-3.8-flash-tts"
    gemini_tts_voice: str = "Charon"
    gemini_tts_style: str = "A calm, natural IELTS examiner speaking clear, conversational English with a warm professional tone and measured pacing."
    ielts_tts_mode: str = "streaming"
    ielts_response_pause_ms: int = 0
    realtime_provider: str = "live"
    realtime_fallback_provider: str = "legacy"
    audio_transport_mode: str = "incremental"
    gemini_live_model: str = "gemini-3.8-live"
    gemini_transcribe_model: str = "gemini-3.5-transcribe"
    gemini_live_transcribe_model: str = "gemini-3.5-transcribe-live"
    gemini_live_voice: str = "Kore"
    cors_origins: tuple[str, ...] = ("http://localhost:3000",)
    allowed_hosts: tuple[str, ...] = ("localhost", "127.0.0.1", "testserver")
    max_audio_bytes: int = 15 * 1024 * 1024
    max_response_chars: int = 240
    response_pause_ms: int = 240
    vad_silence_ms: int = 900
    vad_threshold: float = 7.0
    interruption_threshold: float = 9.0
    ielts_part1_questions: int = 4
    ielts_part3_questions: int = 4
    ielts_preparation_seconds: int = 60
    ielts_long_turn_seconds: int = 120
    database_url: str = "sqlite+aiosqlite:///./conversation.db"
    redis_url: str = "redis://localhost:6379/0"
    jwt_secret: str = "change-me-in-local-env-with-at-least-32-bytes"
    access_token_minutes: int = 60 * 24 * 7
    environment: str = "development"
    secure_cookies: bool = False
    require_websocket_auth: bool = False
    request_rate_limit: int = 120
    request_rate_window_seconds: int = 60
    gemini_timeout_seconds: float = 60.0
    gemini_max_retries: int = 2
    log_level: str = "INFO"


def get_settings() -> Settings:
    environment = os.getenv("ENVIRONMENT", "development").strip().lower()
    if environment not in {"development", "test", "production"}:
        raise RuntimeError("ENVIRONMENT must be development, test, or production")
    default_secret = "change-me-in-local-env-with-at-least-32-bytes"
    jwt_secret = os.getenv("JWT_SECRET", default_secret)
    origins = tuple(
        origin.strip()
        for origin in os.getenv("CORS_ORIGINS", "http://localhost:3000").split(",")
        if origin.strip()
    )
    allowed_hosts = tuple(
        host.strip()
        for host in os.getenv("ALLOWED_HOSTS", "localhost,127.0.0.1,testserver").split(",")
        if host.strip()
    )
    secure_cookies = os.getenv("SECURE_COOKIES", "true" if environment == "production" else "false").lower() == "true"
    require_websocket_auth = os.getenv("REQUIRE_WEBSOCKET_AUTH", "false").lower() == "true"
    database_url = os.getenv("DATABASE_URL", "sqlite+aiosqlite:///./conversation.db")
    redis_url = os.getenv("REDIS_URL", "redis://localhost:6379/0")
    if environment == "production":
        if not os.getenv("GEMINI_API_KEY", "").strip():
            raise RuntimeError("GEMINI_API_KEY must be configured in production")
        if (
            jwt_secret == default_secret
            or len(jwt_secret.encode()) < 32
            or len(set(jwt_secret)) < 8
            or jwt_secret.lower().startswith(("replace-with", "change-me", "your-secret"))
        ):
            raise RuntimeError("JWT_SECRET must be a unique random value of at least 32 bytes in production")
        if not secure_cookies:
            raise RuntimeError("SECURE_COOKIES must be true in production")
        if not require_websocket_auth:
            raise RuntimeError("REQUIRE_WEBSOCKET_AUTH must be true in production")
        parsed_origins = [urlparse(origin) for origin in origins]
        if not origins or any(
            origin.scheme != "https"
            or not origin.netloc
            or origin.username is not None
            or origin.password is not None
            or origin.path not in {"", "/"}
            or origin.query
            or origin.fragment
            or origin.hostname in {"localhost", "127.0.0.1", "0.0.0.0"}
            for origin in parsed_origins
        ):
            raise RuntimeError("CORS_ORIGINS must contain only explicit HTTPS origins in production")
        if not allowed_hosts or any(
            host in {"*", "localhost", "127.0.0.1", "testserver"}
            or "/" in host
            or "*" in host
            or " " in host
            for host in allowed_hosts
        ):
            raise RuntimeError("ALLOWED_HOSTS must contain explicit production hostnames")
        if not database_url.startswith("postgresql+asyncpg://"):
            raise RuntimeError("DATABASE_URL must use the supported postgresql+asyncpg driver in production")
        if not os.getenv("REDIS_URL"):
            raise RuntimeError("REDIS_URL must be explicitly configured in production")
        if urlparse(redis_url).scheme != "rediss":
            raise RuntimeError("REDIS_URL must use TLS (rediss://) in production")
    return Settings(
        gemini_api_key=os.getenv("GEMINI_API_KEY", ""),
        gemini_model=os.getenv("GEMINI_MODEL", "gemini-3.6-flash"),
        gemini_tts_model=os.getenv("GEMINI_TTS_MODEL", "gemini-3.8-flash-tts"),
        gemini_tts_voice=os.getenv("GEMINI_TTS_VOICE", "Charon"),
        gemini_tts_style=os.getenv(
            "GEMINI_TTS_STYLE",
            "A calm, natural IELTS examiner speaking clear, conversational English with a warm professional tone and measured pacing.",
        ),
        ielts_tts_mode=os.getenv("IELTS_TTS_MODE", "streaming").strip().lower(),
        ielts_response_pause_ms=max(0, int(os.getenv("IELTS_RESPONSE_PAUSE_MS", "0"))),
        realtime_provider=os.getenv("REALTIME_PROVIDER", "live").lower(),
        realtime_fallback_provider=os.getenv("REALTIME_FALLBACK_PROVIDER", "legacy").lower(),
        audio_transport_mode=(
            os.getenv("AUDIO_TRANSPORT_MODE", "incremental").strip().lower()
            if os.getenv("AUDIO_TRANSPORT_MODE", "incremental").strip().lower() in {"incremental", "buffered"}
            else "incremental"
        ),
        gemini_live_model=os.getenv("GEMINI_LIVE_MODEL", "gemini-3.8-live"),
        gemini_transcribe_model=os.getenv("GEMINI_TRANSCRIBE_MODEL", "gemini-3.5-transcribe"),
        gemini_live_transcribe_model=os.getenv("GEMINI_LIVE_TRANSCRIBE_MODEL", "gemini-3.5-transcribe-live"),
        gemini_live_voice=os.getenv("GEMINI_LIVE_VOICE", os.getenv("GEMINI_TTS_VOICE", "Kore")),
        cors_origins=origins or ("http://localhost:3000",),
        allowed_hosts=allowed_hosts or ("localhost", "127.0.0.1", "testserver"),
        max_audio_bytes=int(os.getenv("MAX_AUDIO_BYTES", str(15 * 1024 * 1024))),
        max_response_chars=int(os.getenv("MAX_RESPONSE_CHARS", "240")),
        response_pause_ms=int(os.getenv("RESPONSE_PAUSE_MS", "240")),
        vad_silence_ms=int(os.getenv("VAD_SILENCE_MS", "900")),
        vad_threshold=float(os.getenv("VAD_THRESHOLD", "7")),
        interruption_threshold=float(os.getenv("INTERRUPTION_THRESHOLD", "9")),
        ielts_part1_questions=int(os.getenv("IELTS_PART1_QUESTIONS", "4")),
        ielts_part3_questions=int(os.getenv("IELTS_PART3_QUESTIONS", "4")),
        ielts_preparation_seconds=int(os.getenv("IELTS_PREPARATION_SECONDS", "60")),
        ielts_long_turn_seconds=int(os.getenv("IELTS_LONG_TURN_SECONDS", "120")),
        database_url=database_url,
        redis_url=redis_url,
        jwt_secret=jwt_secret,
        access_token_minutes=int(os.getenv("ACCESS_TOKEN_MINUTES", str(60 * 24 * 7))),
        environment=environment,
        secure_cookies=secure_cookies,
        require_websocket_auth=require_websocket_auth,
        request_rate_limit=int(os.getenv("REQUEST_RATE_LIMIT", "120")),
        request_rate_window_seconds=int(os.getenv("REQUEST_RATE_WINDOW_SECONDS", "60")),
        gemini_timeout_seconds=float(os.getenv("GEMINI_TIMEOUT_SECONDS", "60")),
        gemini_max_retries=int(os.getenv("GEMINI_MAX_RETRIES", "2")),
        log_level=os.getenv("LOG_LEVEL", "INFO"),
    )
