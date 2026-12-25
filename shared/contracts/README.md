# Shared contract status

This directory is reserved; it does not currently contain shared schemas consumed by the applications. Backend HTTP models are in `backend/app/api/schemas.py`. Realtime WebSocket message handling is implemented in `backend/app/services/realtime/connection.py` and the browser client under `frontend/app/`.

Changes to the realtime message shapes should be kept compatible across both implementations and covered by the owning frontend/backend tests.
