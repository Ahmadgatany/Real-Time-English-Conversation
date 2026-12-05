# Deployment

No hosting provider or process manager is configured in this repository. Production is designed to support multiple API workers or replicas when they share PostgreSQL and Redis. Redis must be reachable before startup; IELTS WebSocket ownership is held with an expiring, token-checked Redis lease and the API fails closed if it cannot acquire or renew the lease. A crashed worker's lease expires after 30 seconds. General Conversation keeps its existing realtime path.

In local development only, Redis may be unavailable and the existing in-process ownership guard is used; run one backend process in this configuration. It does not provide cross-process guarantees.

For every production instance, configure `ENVIRONMENT=production`, `GEMINI_API_KEY`, a unique random `JWT_SECRET` (at least 32 bytes), explicit HTTPS `CORS_ORIGINS`, explicit `ALLOWED_HOSTS`, `SECURE_COOKIES=true`, `REQUIRE_WEBSOCKET_AUTH=true`, PostgreSQL `DATABASE_URL` using `postgresql+asyncpg://`, and a shared TLS `REDIS_URL` using `rediss://`. The reverse proxy must terminate HTTPS, support WebSocket upgrades, and only trusted proxy networks may supply forwarded headers. Start Uvicorn with `--proxy-headers --forwarded-allow-ips=<trusted-proxy-addresses>`; never use `*` for the trusted proxy list. Set frontend `NEXT_PUBLIC_API_URL` to the HTTPS API origin and `NEXT_PUBLIC_WS_URL` to its WSS WebSocket URL before the production build.

Before starting workers, run `python scripts/migrate.py` once from `backend/` using the deployment's database URL. Startup verifies schema and Redis connectivity and does not migrate the database. No provider-specific worker count, proxy trust list, or infrastructure provisioning is included here; those must be set in the actual hosting platform.
