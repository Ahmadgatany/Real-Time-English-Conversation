# Backend

FastAPI service for authentication, conversation and IELTS APIs, realtime audio, persistence, evaluation, and progress. The ASGI application is `app.main:app`; it serves HTTP routes and the `/ws/conversation` WebSocket.

## Runtime paths

- **General and coach practice:** the default provider is Gemini Live (`GEMINI_LIVE_MODEL`). Browser microphone PCM is bridged through FastAPI to Gemini Live, and generated audio and transcription events return over the browser WebSocket. When Live fails, `REALTIME_FALLBACK_PROVIDER` selects the legacy turn-based WebM/transcription/model/TTS path. Set `REALTIME_PROVIDER=legacy` to select that path directly.
- **IELTS Speaking:** a deterministic state machine and question bank control exam turns and timers. Answers and exam state are persisted. With `IELTS_TTS_MODE=streaming`, examiner text is sent before audio generation and Gemini Interactions streams 24 kHz PCM chunks to the client. The configured model is `GEMINI_TTS_MODEL` (`gemini-3.8-flash-tts` in `.env.example`). A legacy buffered TTS option remains available. The browser can fall back to device speech when examiner audio fails.
- **Evaluation:** IELTS reports use saved answers and return an AI practice estimate. Feedback and exercises use transcript metrics and language-model analysis. Phoneme-level pronunciation analysis is not configured.

## Main modules

| Path | Responsibility |
| --- | --- |
| `app/api/` | Authentication, conversation, evaluation, and progress endpoints and schemas |
| `app/services/realtime/` | WebSocket protocol, realtime session orchestration, IELTS turns, and Redis ownership lease |
| `app/services/ai/` | Gemini Live, Gemini generation/transcription/TTS, and IELTS streaming TTS/STT adapters |
| `app/services/ielts/` | IELTS state machine and question bank |
| `app/services/conversation/` | General conversation turn behavior and lifecycle |
| `app/services/evaluation/` | Speech metrics, feedback, band estimates, and practice exercises |
| `app/db/`, `migrations/` | SQLAlchemy persistence and Alembic schema migrations |
| `scripts/` | Database migration, performance capture, and benchmark tooling |

## Local development

Follow the repository-root setup in [README.md](../README.md). Backend configuration is read from `backend/.env`; `backend/.env.example` is the safe template. Run `python scripts/migrate.py` from this directory before starting Uvicorn. Startup verifies the schema and does not migrate it automatically.

Run backend tests from this directory with `python -m pytest -q`. See [migrations/README.md](migrations/README.md) for supported schema upgrades and deployment cautions.
