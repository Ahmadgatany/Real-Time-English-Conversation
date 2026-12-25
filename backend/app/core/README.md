# Core backend utilities

This package contains environment-backed settings (`config.py`), request rate limiting (`limits.py`), password/JWT helpers (`security.py`), and process-local counters and timing summaries (`observability.py`). `app/main.py` wires these utilities into FastAPI middleware, routes, and application startup.

Settings load from `backend/.env` while process environment variables take precedence. Keep provider credentials out of frontend variables and use the production validation in `config.py` when deploying.
