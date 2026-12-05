import asyncio
from pathlib import Path

from dotenv import load_dotenv

from app.core.config import get_settings
from app.db.database import create_database
from app.db.migrations import HEAD_REVISION, run_database_migrations


async def main() -> None:
    load_dotenv(Path(__file__).resolve().parents[1] / ".env")
    settings = get_settings()
    engine, _ = create_database(settings)
    try:
        await run_database_migrations(engine)
    finally:
        await engine.dispose()
    print(f"Database schema is at migration {HEAD_REVISION}.")


if __name__ == "__main__":
    asyncio.run(main())
