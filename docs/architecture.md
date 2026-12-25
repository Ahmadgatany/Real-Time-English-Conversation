# Architecture

The repository has a Next.js browser client and a FastAPI service. HTTP routes own account, conversation, evaluation, and progress operations. A FastAPI WebSocket carries audio, text, state, and playback events. SQLAlchemy persists users, conversations, messages, exam state, and evaluations; Alembic owns schema changes.

```mermaid
flowchart LR
    UI[Next.js browser] <-->|HTTP and cookie auth| API[FastAPI routes]
    UI <-->|conversation WebSocket| WS[RealtimeConnection]
    WS <-->|audio and transcript events| Live[Gemini Live: general/practice]
    WS -->|IELTS PCM stream| TTS[Gemini Interactions TTS]
    API --> DB[(SQLite locally / PostgreSQL in production)]
    WS --> DB
    API -. production IELTS ownership .-> Redis[(Redis)]
    WS -. production IELTS ownership .-> Redis
```

## Conversation paths

- **General and coach practice:** the default provider is Gemini Live. The browser sends microphone PCM through the backend bridge, which relays Live text/audio events. `AUDIO_TRANSPORT_MODE` selects incremental or buffered Live output; Live input remains incremental. A configurable legacy turn path uses WebM audio, transcription, language-model response, and TTS.
- **IELTS Speaking:** the backend's deterministic exam state machine selects prompts and controls preparation/long-turn timers. It stores answers and state before advancing. The backend sends prompt text before synthesis. `IELTS_TTS_MODE=streaming` uses the configured Gemini Interactions TTS model and forwards ordered 24 kHz s16le PCM chunks to browser-side Web Audio playback. Failed examiner audio can trigger device speech in the client.
- **Evaluation:** completed IELTS answers are evaluated from persisted transcript content. Reports are AI practice estimates rather than official IELTS results. No phoneme-level pronunciation provider is configured.

## Persistence and ownership

SQLite is the local default; production configuration requires PostgreSQL and a TLS Redis URL. Redis provides an expiring, token-checked lease so only one backend connection controls an IELTS exam at a time across workers. A single local backend can use an in-process ownership guard when Redis is unavailable. Production startup fails if PostgreSQL configuration or Redis connectivity is invalid. Application startup verifies migrations; it does not apply them.

`/metrics` exposes process-local counters and timing aggregates. It is not a shared multi-worker metrics store. See the root README for setup and deployment configuration.
