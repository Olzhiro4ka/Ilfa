import argparse
import asyncio
import json
import os
from datetime import date
from uuid import uuid4

from redis.asyncio import Redis

from app.db.database import engine
from app.ingestion.service import ImportService
from app.ingestion.storage import S3Storage
from app.ingestion.worker import import_handlers
from app.invitations.service import reconcile_failed, refresh_calendar
from app.jobs import JobStore, OutboxPublisher, Worker
from app.messaging.service import messaging_handlers

from .refresh import analytics_handlers, refresh, schedule_daily


async def maintain(database, store, imports, publisher):
    while True:
        await schedule_daily(database)
        await store.recover()
        await imports.reconcile()
        async with database.begin() as connection:
            await reconcile_failed(connection)
        async with database.begin() as connection:
            await refresh_calendar(connection)
        await publisher.publish()
        await asyncio.sleep(2)


async def consume(worker):
    while True:
        await worker.poll()


async def run(args):
    database = engine()
    try:
        if args.command == "refresh":
            async with database.begin() as connection:
                result = await refresh(connection, database, as_of_date=args.as_of_date)
            print(json.dumps(result))
            return

        async with Redis.from_url(os.environ.get("REDIS_URL", "redis://localhost:6379/0")) as redis:
            store = JobStore(database, lease_seconds=120)
            imports, handlers = import_handlers(ImportService(database, S3Storage()))
            worker = Worker(
                store,
                redis,
                handlers | analytics_handlers(store) | messaging_handlers(),
                consumer=str(uuid4()),
            )
            async with asyncio.TaskGroup() as group:
                group.create_task(
                    maintain(database, store, imports, OutboxPublisher(database, redis))
                )
                group.create_task(consume(worker))
    finally:
        await database.dispose()


def main():
    parser = argparse.ArgumentParser()
    commands = parser.add_subparsers(dest="command", required=True)
    build = commands.add_parser("refresh")
    build.add_argument("--as-of-date", type=date.fromisoformat)
    commands.add_parser("worker")
    asyncio.run(run(parser.parse_args()))


if __name__ == "__main__":
    main()
