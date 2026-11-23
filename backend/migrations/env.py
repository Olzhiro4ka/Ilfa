import asyncio

from alembic import context

from app.db.database import engine


def migrate(connection):
    context.configure(connection=connection)
    with context.begin_transaction():
        context.run_migrations()


async def run():
    db = engine()
    try:
        async with db.connect() as connection:
            await connection.run_sync(migrate)
    finally:
        await db.dispose()


asyncio.run(run())
