# Database migrations

Alembic owns schema changes. `migrations/versions/0001_baseline.py` records the existing application schema before resumable IELTS exam columns. `0002_ielts_exam_columns.py` adds the nullable `conversations.exam_config` and `conversations.exam_state` JSON columns that were previously added by application bootstrap.

From the `backend` directory, run `python scripts/migrate.py` against the configured `DATABASE_URL` before starting the API. The command creates a fresh database from the migration history. For an unversioned existing database, it compares the live schema with the supported baseline and current schema. It stamps the baseline and applies the IELTS column migration, or stamps the current revision when the schema already contains both IELTS columns. It also handles the known partial bootstrap case where exactly one IELTS column already exists. Unknown or otherwise mismatched schemas are refused without changes.

Application startup does not create or alter tables. It verifies that the recorded Alembic revision is current and that the live schema matches the SQLAlchemy metadata. Back up the database before production migrations. Do not use `alembic downgrade`: downgrades are deliberately disabled because removing tables or IELTS columns could destroy user data.

The supported legacy schemas are the full baseline table set without the two IELTS columns, and the full current table set with both columns. Other historical/partial schemas need a reviewed migration before adoption; the command fails closed rather than guessing.
