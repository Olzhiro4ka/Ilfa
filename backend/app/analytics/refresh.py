import asyncio
import logging
import os
import sys
from datetime import date
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import UUID, uuid4

from sqlalchemy import text

from app.core.audit import record_action
from app.jobs import JobStore, JobType, RetryJob, enqueue

PROJECT = Path(__file__).resolve().parents[3] / "analytics" / "dbt"
LOGGER = logging.getLogger(__name__)
MOSCOW_DATE = "(clock_timestamp() AT TIME ZONE 'Europe/Moscow')::date"


def snapshot_schema(version: UUID) -> str:
    return f"ilfa_snapshot_{version.hex}"


async def schedule_daily(database):
    async with database.begin() as connection:
        await connection.execute(text("SELECT pg_advisory_xact_lock(49004, 2)"))
        today = (await connection.execute(text(f"SELECT {MOSCOW_DATE}"))).scalar_one()
        existing = await connection.execute(
            text("SELECT job_id FROM analytics_daily WHERE as_of_date = :day"), {"day": today}
        )
        if existing.scalar_one_or_none() is None:
            job_id = await enqueue(connection, JobType.ANALYTICS_REFRESH, {})
            await connection.execute(
                text("INSERT INTO analytics_daily (as_of_date, job_id) VALUES (:day, :job)"),
                {"day": today, "job": job_id},
            )


async def capture(database, schema: str, as_of_date: date | None):
    async with database.connect() as connection:
        await connection.execution_options(isolation_level="REPEATABLE READ")
        async with connection.begin():
            metadata = (
                (
                    await connection.execute(
                        text(f"""
                        SELECT coalesce(CAST(:day AS date), {MOSCOW_DATE}) AS as_of_date,
                               statement_timestamp() AS source_captured_at
                    """),
                        {"day": as_of_date},
                    )
                )
                .mappings()
                .one()
            )
            await connection.execute(text(f"CREATE SCHEMA {schema}"))
            await connection.execute(
                text(
                    f"CREATE TABLE {schema}.snapshot_config AS SELECT CAST(:day AS date) AS as_of_date"
                ),
                {"day": metadata["as_of_date"]},
            )
            sources = {
                "visits": "SELECT id AS visit_id, patient_id, visit_date, revenue FROM visits",
                "patients": "SELECT id AS patient_id, surname, given_name FROM patients",
                "visit_services": """
                    SELECT visit_id, line_number, name AS service_name, doctor, quantity, amount
                    FROM visit_services
                """,
                "service_stages": "SELECT start_service, end_service FROM analytics_service_stages",
            }
            for table, query in sources.items():
                await connection.execute(text(f"CREATE TABLE {schema}.source_{table} AS {query}"))
    return dict(metadata)


async def build(database, schema: str, *, store: JobStore | None = None, job=None):
    url = database.url
    environment = {
        **os.environ,
        "ILFA_DBT_HOST": url.host or "/tmp",
        "ILFA_DBT_PORT": str(url.port or 5432),
        "ILFA_DBT_USER": url.username or os.environ["USER"],
        "ILFA_DBT_PASSWORD": url.password or "",
        "ILFA_DBT_DATABASE": url.database,
        "ILFA_DBT_SCHEMA": schema,
        "DBT_SEND_ANONYMOUS_USAGE_STATS": "false",
    }
    with TemporaryDirectory(prefix="ilfa-dbt-") as work:
        process = await asyncio.create_subprocess_exec(
            str(Path(sys.executable).with_name("dbt")),
            "build",
            "--project-dir",
            str(PROJECT),
            "--profiles-dir",
            str(PROJECT),
            "--target-path",
            work,
            "--log-path",
            work,
            "--no-use-colors",
            env=environment,
            stdout=asyncio.subprocess.DEVNULL,
            stderr=asyncio.subprocess.DEVNULL,
        )
        waiter = asyncio.create_task(process.wait())
        try:
            async with asyncio.timeout(900):
                if store is None:
                    await asyncio.shield(waiter)
                else:
                    while not waiter.done():
                        done, _ = await asyncio.wait(
                            {waiter}, timeout=min(store.lease_seconds / 3, 15)
                        )
                        if not done and not await store.renew(job):
                            raise RetryJob
            if waiter.result() != 0:
                raise RetryJob
        finally:
            if process.returncode is None:
                process.kill()
            await waiter


async def refresh(connection, database, *, as_of_date=None, store=None, job=None):
    while not await connection.scalar(text("SELECT pg_try_advisory_xact_lock(49004, 1)")):
        if store is None:
            raise RetryJob
        # Contention should not consume retries while another version is building.
        await asyncio.sleep(min(store.lease_seconds / 4, 5))
        if not await store.renew(job):
            raise RetryJob

    version = uuid4()
    schema = snapshot_schema(version)
    try:
        metadata = await capture(database, schema, as_of_date)
        await build(database, schema, store=store, job=job)
        async with connection.begin_nested():
            await connection.execute(
                text("INSERT INTO analytics_snapshot_versions (version) VALUES (:version)"),
                {"version": version},
            )
            await connection.execute(
                text("""
                    INSERT INTO analytics_snapshot (version, as_of_date, source_captured_at, published_at)
                    VALUES (:version, :as_of_date, :source_captured_at, clock_timestamp())
                    ON CONFLICT (singleton) DO UPDATE SET
                        version = excluded.version, as_of_date = excluded.as_of_date,
                        source_captured_at = excluded.source_captured_at,
                        published_at = excluded.published_at
                """),
                {"version": version, **metadata},
            )
            from app.invitations.service import refresh_reviews

            await refresh_reviews(connection)
    except (Exception, asyncio.CancelledError):
        async with database.begin() as cleanup:
            await cleanup.execute(text(f"DROP SCHEMA IF EXISTS {schema} CASCADE"))
        raise
    await record_action(connection, "system", "analytics.publish", version)
    return {"version": str(version)}


def analytics_handlers(store: JobStore):
    async def handle(connection, job):
        try:
            return await refresh(connection, store.engine, store=store, job=job)
        except (OSError, TimeoutError, RetryJob):
            LOGGER.warning("analytics_build_failed")
            raise RetryJob from None

    return {JobType.ANALYTICS_REFRESH: handle}
