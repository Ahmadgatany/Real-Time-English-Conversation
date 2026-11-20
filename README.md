# Real-Time English Conversation

An AI-powered English speaking practice app with live voice conversations, IELTS Speaking practice, AI-generated feedback, and a coach practice loop. The repository contains a Next.js frontend, a FastAPI backend, and a set of latency benchmarks for comparing realtime audio delivery modes.

## What you can do

- Create an account and practice a free conversation or choose a suggested topic.
- Speak and listen in realtime. The browser streams microphone audio to the backend over WebSocket; the backend connects to Gemini Live and keeps provider credentials server-side.
- Take a timed IELTS Speaking exam with Parts 1, 2, and 3.
- Review an AI-generated IELTS estimate, get targeted exercises, and track practice trends. Estimates are for practice only and are not official IELTS scores. Phoneme-level pronunciation analysis is not configured, so pronunciation feedback is limited.
- Review conversation history and account preferences.
- Inspect per-turn voice latency and download a JSON benchmark export from a conversation.

## Project layout

| Path | Purpose |
| --- | --- |
| `frontend/` | Next.js application, conversation UI, microphone capture, audio playback, and browser tests |
| `backend/` | FastAPI API, authentication, persistence, realtime audio bridge, IELTS evaluation, and practice services |
| `shared/` | Reserved for cross-application configuration and API contracts |
| `tests/` | Cross-cutting test documentation and contract test area |
| `benchmarks/latency/` | Baseline, curated experiment captures, and analysis tools for realtime latency |
| `docs/` | Product phases and architecture notes |
| `infrastructure/` | Local Redis Compose definition and deployment/observability notes |

## Requirements

- Python 3.11 or newer
- Node.js 20.9 or newer and npm
- A Gemini API key for AI and voice features
- A modern browser with microphone permissions, `MediaRecorder`, and Web Audio support
- Redis is optional for local development; the backend reports when it is unavailable

## Run locally

### 1. Configure and start the backend

From the repository root, run these PowerShell commands:

```powershell
cd backend
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -e ".[dev]"
Copy-Item .env.example .env
```

Edit `backend/.env` and set `GEMINI_API_KEY`. The example configures SQLite for local persistence. The database schema is initialized when the API starts; to initialize it explicitly, run `.\.venv\Scripts\python.exe scripts/migrate.py` from `backend/`.

Start the API:

```powershell
.\.venv\Scripts\python.exe -m uvicorn app.main:app --reload --port 8000 --env-file .env
```

The API health endpoint is `http://localhost:8000/health`; interactive API docs are at `http://localhost:8000/docs`.

### 2. Configure and start the frontend

In a second terminal, from the repository root:

```powershell
cd frontend
npm install
Copy-Item .env.example .env.local
npm run dev
```

The frontend example points to the local API at `http://localhost:8000` and WebSocket at `ws://localhost:8000/ws/conversation`. Open `http://localhost:3000`, create an account, and allow microphone access.

Each conversation turn is user-controlled: select **Speak** to record and **Finish & respond** when you are ready for the assistant. The microphone does not stop on silence or reopen automatically after a reply.

### Optional Redis

Redis is not required for a local session. To start the included Redis service from the repository root:

```powershell
docker compose -f infrastructure/docker/docker-compose.yml up -d
```

## Realtime audio modes

General and coach-practice sessions use Gemini Live by default. Microphone PCM audio is sent incrementally. Set `AUDIO_TRANSPORT_MODE=buffered` in `backend/.env` to buffer assistant audio output for comparison; input audio remains incremental in both modes. If a Live connection fails, the backend can fall back to the legacy WebM, transcription, language-model, and text-to-speech pipeline.

IELTS exam sessions currently use the deterministic legacy examiner flow. Its question counts and Part 2 timers can be configured with `IELTS_PART1_QUESTIONS`, `IELTS_PART3_QUESTIONS`, `IELTS_PREPARATION_SECONDS`, and `IELTS_LONG_TURN_SECONDS`.

See [backend/.env.example](backend/.env.example) and [frontend/.env.example](frontend/.env.example) for the available settings. Keep real `.env` files and provider keys local; never put the Gemini key in a `NEXT_PUBLIC_` variable or commit it.

## Latency benchmarks

The benchmark collection is kept separate from ordinary app output:

- `benchmarks/latency/baseline.json` stores the baseline.
- `benchmarks/latency/experiments/` contains three curated Buffered/Incremental experiment pairs.
- `benchmarks/latency/ab_analysis/analyze_ab_experiments.py` compares experiment folders and writes a Markdown report plus CSVs for turn-level results, session results, metric statistics, and validation issues.
- `benchmarks/latency/runs/` is the destination for timestamped local captures and is gitignored. Review individual captures before publishing if they should become part of the curated evidence.

The A/B analyzer expects one JSON export in each folder whose name ends with `Buffered` or `Incremental`. Point it at a directory containing those paired folders:

```powershell
python benchmarks/latency/ab_analysis/analyze_ab_experiments.py "C:\path\to\paired-experiments"
```

By default, output is written to `benchmarks/latency/ab_analysis/output/`. Choose another destination with `--output-dir`. The report covers time to first text, first browser audio, playback start, and playback completion. It validates model, transport, session metadata, and turn counts; it pairs turns by array position because exports do not contain prompt text or prompt IDs. Read the generated validation report before drawing conclusions from a comparison.

### Current A/B results

The current report compares three experiment pairs (30 turns per mode). The table shows mean latency across the measured turns and the average of the three per-session paired improvements; positive percentages favor Incremental.

| Metric | Buffered mean | Incremental mean | Mean session improvement |
| --- | ---: | ---: | ---: |
| Time to first text (TTFT) | 954 ms | 901 ms | 6.24% |
| First audio in browser | 8,414 ms | 902 ms | 89.12% |
| Playback start | 8,569 ms | 983 ms | 88.38% |
| Playback complete | 15,954 ms | 8,102 ms | 48.93% |

Incremental output shows a large first-audio and playback-start advantage in these captures. TTFT is less conclusive: one Incremental turn took 4,869 ms, compared with 741 ms and 967 ms on its neighboring turns. That observation materially affects the average paired-turn percentage. The three-session TTFT comparison favors Incremental overall, but one session slightly favors Buffered, so the small TTFT difference is sensitive to individual turns.

Treat these results as directional evidence, not a controlled performance guarantee. The exports validate the paired metadata and contain 30 measurements per mode, but they do not include prompt text or IDs, so prompt equivalence cannot be confirmed. The Buffered and Incremental captures for Experiment 2 were collected on different dates. The audit discusses the outlier and aggregation choices in detail: [A/B results report](benchmarks/latency/ab_analysis/output/ab_analysis_report.md) and [results audit](benchmarks/latency/ab_analysis/output/ab_analysis_audit.md).

## Development checks

Run the backend tests from `backend/`:

```powershell
python -m pytest -q
```

Run the frontend type check and tests from `frontend/`:

```powershell
npm run lint
npm test -- --run
```

To build the frontend for production:

```powershell
npm run build
```

## Deployment notes

For production, use HTTPS and a reverse proxy that supports WebSocket upgrades. Configure a strong `JWT_SECRET`, set `ENVIRONMENT=production`, enable `SECURE_COOKIES` and `REQUIRE_WEBSOCKET_AUTH`, and keep credentials in the deployment's secret manager. SQLite is intended for local development; use a managed database and backups for production. Redis is recommended when rate limits or session state must be shared across multiple backend workers. `/metrics` exposes in-process counters, which should be forwarded to shared monitoring in a multi-worker deployment.
