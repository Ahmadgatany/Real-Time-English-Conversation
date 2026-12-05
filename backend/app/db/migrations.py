import asyncio
from pathlib import Path

from alembic import command
from alembic.autogenerate import compare_metadata
from alembic.config import Config
from alembic.migration import MigrationContext
from sqlalchemy import inspect, text
from sqlalchemy.engine import Connection
from sqlalchemy.ext.asyncio import AsyncEngine

from app.db.models import Base

BASELINE_REVISION = "0001_baseline"
HEAD_REVISION = "0002_ielts_exam"
_IELTS_COLUMNS = {"exam_config", "exam_state"}


def migration_config(database_url: str) -> Config:
    config = Config(str(Path(__file__).resolve().parents[2] / "alembic.ini"))
    config.set_main_option("sqlalchemy.url", database_url.replace("%", "%%"))
    return config


def _is_ielts_column_variant(differences: list[tuple]) -> bool:
    added_columns = {
        (difference[2], difference[3].name)
        for difference in differences
        if difference[0] == "add_column" and len(difference) > 3
    }
    return len(differences) == len(added_columns) and added_columns.issubset(
        {("conversations", column) for column in _IELTS_COLUMNS}
    )


def _schema_state(connection: Connection) -> tuple[str, str | None]:
    inspector = inspect(connection)
    tables = set(inspector.get_table_names())
    has_version_table = "alembic_version" in tables
    application_tables = tables - {"alembic_version"}
    if not application_tables:
        if has_version_table:
            raise RuntimeError("Database has an Alembic version table but no application tables")
        return "fresh", None

    revision = None
    if has_version_table:
        revisions = connection.execute(text("SELECT version_num FROM alembic_version")).scalars().all()
        if len(revisions) != 1:
            raise RuntimeError("Database migration history is empty or has multiple heads")
        revision = revisions[0]

    differences = compare_metadata(MigrationContext.configure(connection), Base.metadata)
    is_head_schema = not differences
    is_ielts_column_variant = _is_ielts_column_variant(differences)

    if revision is None:
        if is_head_schema:
            return "adopt_head", None
        if is_ielts_column_variant:
            return "adopt_baseline", None
        raise RuntimeError(
            "Unversioned database does not exactly match the supported baseline or current schema; "
            f"refusing automatic adoption. Alembic differences: {differences!r}"
        )

    if revision == BASELINE_REVISION:
        if is_ielts_column_variant:
            return "upgrade", revision
        if is_head_schema:
            return "adopt_head", revision
    elif revision == HEAD_REVISION and is_head_schema:
        return "current", revision

    raise RuntimeError(
        f"Database revision {revision!r} does not match its inspected schema; "
        f"refusing to modify it. Alembic differences: {differences!r}"
    )


async def _inspect_schema(engine: AsyncEngine) -> tuple[str, str | None]:
    async with engine.connect() as connection:
        return await connection.run_sync(_schema_state)


async def run_database_migrations(engine: AsyncEngine) -> None:
    """Safely adopt a recognized legacy schema, then upgrade it to Alembic head."""
    action, _ = await _inspect_schema(engine)
    if action == "current":
        return

    config = migration_config(engine.url.render_as_string(hide_password=False))
    if action == "adopt_head":
        await asyncio.to_thread(command.stamp, config, HEAD_REVISION)
        return
    if action == "adopt_baseline":
        await asyncio.to_thread(command.stamp, config, BASELINE_REVISION)
    await asyncio.to_thread(command.upgrade, config, "head")


async def verify_database_migrations(engine: AsyncEngine) -> None:
    """Read-only startup guard: require the current revision and matching schema."""
    action, revision = await _inspect_schema(engine)
    if action != "current" or revision != HEAD_REVISION:
        raise RuntimeError(
            "Database migrations are not current. From the backend directory, run "
            "python scripts/migrate.py before starting the application."
        )
