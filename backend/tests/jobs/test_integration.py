import asyncio
import multiprocessing
import os
from dataclasses import dataclass
from uuid import uuid4

import pytest
from redis.asyncio import Redis
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine, create_async_engine

from app.jobs import JobStore, JobType, OutboxPublisher, RetryJob, Worker, enqueue

TYPE = JobType.IMPORT_FILE
GROUP = "workers"


class WorkerCrash(BaseException):
    pass


@dataclass
class Queue:
    engine: AsyncEngine
    redis: Redis
    stream: str
    schema: str

    @property
    def store(self):
        return JobStore(self.engine)

    @property
    def publisher(self):
        return OutboxPublisher(self.engine, self.redis, stream=self.stream)

    def worker(self, handler, consumer="first"):
        return Worker(
            self.store,
            self.redis,
            {TYPE: handler},
            stream=self.stream,
            consumer=consumer,
            reclaim_idle_ms=1,
        )

    async def add(self, *, max_attempts=5):
        async with self.engine.begin() as connection:
            return await enqueue(connection, TYPE, {}, max_attempts=max_attempts)

    async def get(self, job_id):
        async with self.engine.connect() as connection:
            return (
                await connection.execute(
                    text("SELECT * FROM jobs WHERE id = :id"),
                    {"id": job_id},
                )
            ).one()

    async def expire(self, job_id):
        async with self.engine.begin() as connection:
            await connection.execute(
                text("UPDATE jobs SET lease_until = clock_timestamp() WHERE id = :id"),
                {"id": job_id},
            )

    async def assert_success(self, job_id, *, attempts):
        row = await self.get(job_id)
        assert (row.status, row.result, row.attempts) == ("succeeded", {"count": 1}, attempts)
        assert row.lease_token is None
        assert row.lease_until is None
        async with self.engine.connect() as connection:
            assert (
                await connection.execute(
                    text("SELECT count(*) FROM job_test_results WHERE job_id = :id"),
                    {"id": job_id},
                )
            ).scalar_one() == 1
        assert (await self.redis.xpending(self.stream, GROUP))["pending"] == 0


async def handler(connection, job):
    await connection.execute(
        text("INSERT INTO job_test_results (job_id) VALUES (:id)"),
        {"id": job.id},
    )
    return {"count": 1}


def crash_worker_process(schema, stream, *, after_commit):
    async def run():
        engine = create_async_engine(
            os.environ["JOBS_TEST_DATABASE_URL"],
            connect_args={"server_settings": {"search_path": schema}},
        )
        redis = Redis.from_url(os.environ["JOBS_TEST_REDIS_URL"])
        queue = Queue(engine, redis, stream, schema)

        async def crashing_handler(connection, job):
            result = await handler(connection, job)
            if not after_commit:
                os._exit(71)
            return result

        async def crashing_ack(*args):
            os._exit(72)

        if after_commit:
            redis.xack = crashing_ack
        await queue.worker(crashing_handler, "crash").poll()

    asyncio.run(run())


async def run_crashing_worker(queue, *, after_commit):
    process = multiprocessing.get_context("spawn").Process(
        target=crash_worker_process,
        args=(queue.schema, queue.stream),
        kwargs={"after_commit": after_commit},
    )
    process.start()
    try:
        await asyncio.to_thread(process.join, 10)
        assert process.exitcode == (72 if after_commit else 71)
    finally:
        if process.is_alive():
            process.kill()
            await asyncio.to_thread(process.join)
        process.close()


async def crash_before_commit(queue, monkeypatch):
    job_id = await queue.add()
    await queue.publisher.publish()

    await run_crashing_worker(queue, after_commit=False)
    assert (await queue.get(job_id)).status == "running"
    assert (await queue.redis.xpending(queue.stream, GROUP))["pending"] == 1
    await queue.expire(job_id)
    await asyncio.sleep(0.01)
    assert await queue.worker(handler, "replacement").poll() == 1
    await queue.assert_success(job_id, attempts=2)


async def crash_after_commit(queue, monkeypatch):
    job_id = await queue.add()
    await queue.publisher.publish()

    await run_crashing_worker(queue, after_commit=True)
    assert (await queue.get(job_id)).status == "succeeded"
    assert (await queue.redis.xpending(queue.stream, GROUP))["pending"] == 1
    await asyncio.sleep(0.01)
    assert await queue.worker(handler, "replacement").poll() == 1
    await queue.assert_success(job_id, attempts=1)


async def concurrent_workers(queue, monkeypatch):
    job_id = await queue.add()
    fields = {"job_id": str(job_id), "type": TYPE.value}
    await queue.publisher.publish()
    await queue.redis.xadd(queue.stream, fields)
    await queue.redis.xgroup_create(queue.stream, GROUP, id="0-0")
    entered = asyncio.Event()
    release = asyncio.Event()

    async def paused(connection, job):
        entered.set()
        await release.wait()
        return await handler(connection, job)

    async with asyncio.TaskGroup() as tasks:
        tasks.create_task(queue.worker(paused).poll(count=1))
        await asyncio.wait_for(entered.wait(), timeout=5)
        assert await queue.worker(handler, "second").poll(count=1) >= 1
        assert (await queue.get(job_id)).attempts == 1
        release.set()
    await asyncio.sleep(0.01)
    await queue.worker(handler, "cleanup").poll()
    await queue.assert_success(job_id, attempts=1)


async def repeated_publication(queue, monkeypatch):
    job_id = await queue.add()
    xadd = queue.redis.xadd

    async def crash_publish(*args):
        await xadd(*args)
        raise WorkerCrash

    with monkeypatch.context() as patch:
        patch.setattr(queue.redis, "xadd", crash_publish)
        with pytest.raises(WorkerCrash):
            await queue.publisher.publish()
    assert await queue.publisher.publish() == 1
    messages = await queue.redis.xrange(queue.stream)
    assert [fields for _, fields in messages] == [{"job_id": str(job_id), "type": TYPE.value}] * 2
    assert await queue.worker(handler).poll() == 2
    await queue.assert_success(job_id, attempts=1)


async def lost_redis_entry(queue, monkeypatch):
    job_id = await queue.add()
    await queue.publisher.publish()
    await queue.redis.delete(queue.stream)
    assert await queue.publisher.publish() == 0
    await asyncio.sleep(0.01)
    assert await queue.store.recover(republish_seconds=0.001) == 1
    assert await queue.publisher.publish() == 1
    assert await queue.worker(handler).poll() == 1
    await queue.assert_success(job_id, attempts=1)


async def lost_entry_with_expired_lease(queue, monkeypatch):
    job_id = await queue.add()
    assert await queue.publisher.publish() == 1
    assert await queue.store.claim(job_id, TYPE)
    await queue.redis.delete(queue.stream)
    await queue.expire(job_id)
    await asyncio.sleep(0.01)
    assert await queue.store.recover(republish_seconds=0.001) == 1
    assert await queue.publisher.publish() == 1
    assert await queue.worker(handler).poll() == 1
    await queue.assert_success(job_id, attempts=2)


async def lease_fencing_and_exhaustion(queue, monkeypatch):
    job_id = await queue.add(max_attempts=2)
    old = await queue.store.claim(job_id, TYPE)
    assert await queue.store.renew(old)
    await queue.expire(job_id)
    current = await queue.store.claim(job_id, TYPE)
    assert current.lease_token != old.lease_token
    assert not await queue.store.renew(old)
    assert not await queue.store.fail(old, retry=True)
    async with queue.engine.begin() as connection:
        assert not await queue.store.succeed(connection, old, {})
    await queue.expire(job_id)
    assert await queue.store.recover() == 1
    assert await queue.store.recover() == 0
    row = await queue.get(job_id)
    assert (row.status, row.attempts, row.last_error) == ("failed", 2, "lease_expired")
    assert await queue.store.metrics() == {
        "retries_total": 1,
        "oldest_job_age_seconds": 0,
        "unhandled_errors_total": 1,
    }


async def retry_backoff(queue, monkeypatch):
    job_id = await queue.add(max_attempts=2)
    await queue.publisher.publish()

    async def retry(connection, job):
        await handler(connection, job)
        raise RetryJob

    await queue.worker(retry).poll()
    row = await queue.get(job_id)
    assert (row.status, row.attempts, row.last_error) == ("pending", 1, "retry_requested")
    assert (row.next_run_at - row.created_at).total_seconds() >= 1
    assert await queue.publisher.publish() == 0
    assert (await queue.store.metrics())["oldest_job_age_seconds"] > 0
    await asyncio.sleep(1)
    assert await queue.publisher.publish() == 1
    await queue.worker(retry).poll()
    assert (await queue.get(job_id)).status == "failed"
    async with queue.engine.connect() as connection:
        assert (
            await connection.execute(text("SELECT count(*) FROM job_test_results"))
        ).scalar() == 0


async def atomic_enqueue(queue, monkeypatch):
    async with queue.engine.connect() as connection:
        transaction = await connection.begin()
        job_id = await enqueue(connection, TYPE, {})
        await connection.execute(
            text("INSERT INTO job_test_results (job_id) VALUES (:id)"),
            {"id": job_id},
        )
        assert await queue.publisher.publish() == 0
        await transaction.rollback()
        assert (await connection.execute(text("SELECT count(*) FROM jobs"))).scalar() == 0
        assert (await connection.execute(text("SELECT count(*) FROM job_outbox"))).scalar() == 0
        assert (
            await connection.execute(text("SELECT count(*) FROM job_test_results"))
        ).scalar() == 0


@pytest.mark.parametrize(
    "scenario",
    [
        crash_before_commit,
        crash_after_commit,
        concurrent_workers,
        repeated_publication,
        lost_redis_entry,
        lost_entry_with_expired_lease,
        lease_fencing_and_exhaustion,
        retry_backoff,
        atomic_enqueue,
    ],
)
def test_postgres_and_redis(scenario, monkeypatch):
    pg_url = os.getenv("JOBS_TEST_DATABASE_URL")
    redis_url = os.getenv("JOBS_TEST_REDIS_URL")
    if not pg_url or not redis_url:
        pytest.skip("Set JOBS_TEST_DATABASE_URL and JOBS_TEST_REDIS_URL")

    async def run():
        from importlib import import_module

        from alembic.migration import MigrationContext
        from alembic.operations import Operations

        schema = f"jobs_test_{uuid4().hex}"
        engine = create_async_engine(
            pg_url,
            connect_args={"server_settings": {"search_path": schema}},
        )
        redis = Redis.from_url(redis_url, decode_responses=True)
        queue = Queue(engine, redis, f"ilfa:{schema}", schema)

        def upgrade(connection):
            revision = import_module("migrations.versions.a02_jobs")
            with Operations.context(MigrationContext.configure(connection)):
                revision.upgrade()

        try:
            async with engine.begin() as connection:
                await connection.execute(text(f"CREATE SCHEMA {schema}"))
                await connection.run_sync(upgrade)
                await connection.execute(text("CREATE TABLE job_test_results (job_id uuid)"))
            await scenario(queue, monkeypatch)
        finally:
            try:
                async with engine.begin() as connection:
                    await connection.execute(text(f"DROP SCHEMA IF EXISTS {schema} CASCADE"))
                await redis.delete(queue.stream)
            finally:
                await engine.dispose()
                await redis.aclose()

    asyncio.run(run())
