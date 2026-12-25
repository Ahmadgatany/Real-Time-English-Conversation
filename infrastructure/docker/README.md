# Local Docker services

`docker-compose.yml` starts Redis 7 with a persistent named volume and exposes port `6379` for local backend development. Start it from the repository root:

```powershell
docker compose -f infrastructure/docker/docker-compose.yml up -d
```

The compose file does not containerize the frontend or backend and is not a production deployment definition. In local development Redis is optional when running a single API process; production requires an externally managed shared TLS Redis service.
