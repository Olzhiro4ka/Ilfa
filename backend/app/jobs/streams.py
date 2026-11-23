from collections.abc import Awaitable, Callable, Mapping
from typing import Any
from uuid import UUID

from redis.asyncio import Redis
from redis.exceptions import ResponseError
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine

from .store import Job, JobStore, JobType, RetryJob

Handler = Callable[[AsyncConnection, Job], Awaitable[Any]]


class OutboxPublisher:
    def __init__(self, engine: AsyncEngine, redis: Redis, *, stream: str = "ilfa:jobs"):
        self.engine = engine
        self.redis = redis
        self.stream = stream

    async def publish(self, *, limit: int = 100) -> int:
        async with self.engine.begin() as connection:
            rows = (
                await connection.execute(
                    text("""
                    SELECT job_id, type FROM job_outbox
                    WHERE published_at IS NULL AND available_at <= clock_timestamp()
                    ORDER BY available_at, job_id LIMIT :limit FOR UPDATE SKIP LOCKED
                """),
                    {"limit": limit},
                )
            ).all()
            for row in rows:
                await self.redis.xadd(self.stream, {"job_id": str(row.job_id), "type": row.type})
                await connection.execute(
                    text(
                        "UPDATE job_outbox SET published_at = clock_timestamp() WHERE job_id = :id"
                    ),
                    {"id": row.job_id},
                )
        return len(rows)


class _LeaseLost(Exception):
    pass


class _HandlerFailed(Exception):
    def __init__(self, *, retry: bool):
        self.retry = retry


class Worker:
    def __init__(
        self,
        store: JobStore,
        redis: Redis,
        handlers: Mapping[JobType, Handler],
        *,
        consumer: str,
        stream: str = "ilfa:jobs",
        group: str = "workers",
        reclaim_idle_ms: int = 60_000,
    ):
        if reclaim_idle_ms < 1:
            raise ValueError("reclaim_idle_ms must be positive")
        self.store = store
        self.redis = redis
        self.handlers = dict(handlers)
        self.consumer = consumer
        self.stream = stream
        self.group = group
        self.reclaim_idle_ms = reclaim_idle_ms
        self._cursor = "0-0"

    async def _ensure_group(self) -> None:
        try:
            await self.redis.xgroup_create(self.stream, self.group, id="0-0", mkstream=True)
        except ResponseError as error:
            if not str(error).startswith("BUSYGROUP "):
                raise

    async def poll(self, *, count: int = 20) -> int:
        """Reclaim abandoned deliveries, then read new entries without blocking."""
        if count < 1:
            raise ValueError("count must be positive")
        try:
            return await self._poll(count)
        except ResponseError as error:
            if not str(error).startswith("NOGROUP "):
                raise
        await self._ensure_group()
        self._cursor = "0-0"
        return await self._poll(count)

    async def _poll(self, count: int) -> int:
        claimed = await self.redis.xautoclaim(
            self.stream,
            self.group,
            self.consumer,
            self.reclaim_idle_ms,
            start_id=self._cursor,
            count=count,
        )
        self._cursor, entries = claimed[:2]
        for entry_id, fields in entries:
            await self.process(entry_id, fields)
        batches = await self.redis.xreadgroup(
            self.group,
            self.consumer,
            {self.stream: ">"},
            count=count,
        )
        processed = len(entries)
        for _, entries in batches:
            for entry_id, fields in entries:
                await self.process(entry_id, fields)
                processed += 1
        return processed

    async def process(
        self, entry_id: str | bytes, fields: Mapping[str | bytes, str | bytes]
    ) -> None:
        """Process one delivered entry and acknowledge after the database transaction."""
        try:
            decoded = {
                key.decode() if isinstance(key, bytes) else key: value.decode()
                if isinstance(value, bytes)
                else value
                for key, value in fields.items()
            }
            job_id = UUID(decoded["job_id"])
            job_type = JobType(decoded["type"])
        except (KeyError, ValueError):
            await self.redis.xack(self.stream, self.group, entry_id)
            return
        job = await self.store.claim(job_id, job_type)
        if job is None:
            acknowledge = not await self.store.is_running(job_id, job_type)
        else:
            acknowledge = await self._execute(job)
        if acknowledge:
            await self.redis.xack(self.stream, self.group, entry_id)

    async def _execute(self, job: Job) -> bool:
        try:
            async with self.store.engine.begin() as connection:
                try:
                    result = await self.handlers[job.type](connection, job)
                except Exception as error:
                    raise _HandlerFailed(retry=isinstance(error, RetryJob)) from error
                try:
                    completed = await self.store.succeed(connection, job, result)
                except (TypeError, ValueError, RecursionError) as error:
                    raise _HandlerFailed(retry=False) from error
                if not completed:
                    raise _LeaseLost
        except _HandlerFailed as error:
            return await self.store.fail(job, retry=error.retry)
        except _LeaseLost:
            # The handler transaction rolled back. PostgreSQL recovery owns the next attempt.
            return False
        return True
