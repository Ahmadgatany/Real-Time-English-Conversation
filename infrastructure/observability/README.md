# Observability

The API exposes `GET /metrics` as a process-local JSON snapshot of counters and timing aggregates. Timing summaries include count, average, minimum, maximum, P50, and P95. Application and IELTS turn details are written through Python logging; latency benchmark exports are available from conversation endpoints.

The in-memory metrics are not shared across Uvicorn workers and reset on process restart. This repository does not configure an external metrics collector, tracing backend, dashboard, or alerting service. See `backend/app/core/observability.py` for the current metrics implementation.
