# Database

`models.py` defines SQLAlchemy records for users, conversations, messages, statistics, evaluations, and practice attempts. `database.py` creates the async engine and session factory from `DATABASE_URL`. `migrations.py` runs or verifies the Alembic revision at startup.

Use `backend/scripts/migrate.py` for schema changes; application startup only verifies the schema. SQLite is the local default and production requires PostgreSQL with the `asyncpg` driver. See [migration guidance](../../migrations/README.md) before upgrading an existing database.
