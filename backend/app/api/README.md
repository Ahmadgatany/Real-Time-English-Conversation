# API layer

`auth.py`, `conversations.py`, `evaluation.py`, and `progress.py` define the FastAPI HTTP routes. `schemas.py` contains request and response models; `deps.py` supplies authenticated-user and async database-session dependencies.

The WebSocket route is registered in `app/main.py` and delegates connection handling to `app/services/realtime/connection.py`. Keep HTTP request parsing and response shaping in this layer; provider calls and domain transitions belong in services.
