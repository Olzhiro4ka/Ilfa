import os
from pathlib import Path

from alembic.config import Config
from alembic.script import ScriptDirectory
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine


def engine():
    return create_async_engine(os.environ["DATABASE_URL"], pool_pre_ping=True)


def migration_head():
    config = Config()
    config.set_main_option(
        "script_location", str(Path(__file__).resolve().parents[2] / "migrations")
    )
    return ScriptDirectory.from_config(config).get_current_head()


async def check_revision():
    db = engine()
    try:
        async with db.connect() as connection:
            revisions = (
                (await connection.execute(text("SELECT version_num FROM alembic_version")))
                .scalars()
                .all()
            )
            return revisions == [migration_head()]
    finally:
        await db.dispose()
