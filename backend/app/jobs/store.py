import json
from dataclasses import dataclass
from enum import StrEnum
from typing import Any
from uuid import UUID, uuid4

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine


class JobType(StrEnum):
    IMPORT_FILE = "import.file"
    ANALYTICS_REFRESH = "analytics.refresh"
    MESSAGE_SEND = "message.send"


class RetryJob(Exception):
    """The handler determined it is safe to retry."""


@dataclass(frozen=True)
class Job:
    id: UUID
    type: JobType
    payload: dict[str, Any]
    attempts: int
    max_attempts: int
    lease_token: UUID


async def enqueue(
    connection: AsyncConnection,
    job_type: JobType,
    payload: dict[str, Any],
    *,
    max_attempts: int = 5,
) -> UUID:
    """Call inside the transaction that writes the domain record."""
    if not connection.in_transaction():
        raise ValueError("enqueue requires a caller-owned transaction")
    if max_attempts < 1:
        raise ValueError("max_attempts must be positive")
    job_id = uuid4()
    await connection.execute(
        text("""
            WITH created AS (
                INSERT INTO jobs (id, type, payload, max_attempts)
                VALUES (:id, :type, CAST(:payload AS jsonb), :max_attempts)
                RETURNING id, type, next_run_at
            )
            INSERT INTO job_outbox (job_id, type, available_at)
            SELECT id, type, next_run_at FROM created
        """),
        {
            "id": job_id,
            "type": JobType(job_type).value,
            "payload": json.dumps(payload, allow_nan=False),
            "max_attempts": max_attempts,
        },
    )
    return job_id


class JobStore:
    def __init__(self, engine: AsyncEngine, *, lease_seconds: float = 60):
        if lease_seconds <= 0:
            raise ValueError("lease_seconds must be positive")
        self.engine = engine
        self.lease_seconds = lease_seconds

    async def claim(self, job_id: UUID, job_type: JobType) -> Job | None:
        token = uuid4()
        async with self.engine.begin() as connection:
            row = (
                await connection.execute(
                    text("""
                    UPDATE jobs
                    SET status = 'running', attempts = attempts + 1, lease_token = :token,
                        lease_until = clock_timestamp() + make_interval(secs => :seconds)
                    WHERE id = :id AND type = :type AND attempts < max_attempts
                      AND ((status = 'pending' AND next_run_at <= clock_timestamp())
                        OR (status = 'running' AND lease_until <= clock_timestamp()))
                    RETURNING payload, attempts, max_attempts
                """),
                    {
                        "id": job_id,
                        "type": job_type.value,
                        "token": token,
                        "seconds": self.lease_seconds,
                    },
                )
            ).one_or_none()
        if row is None:
            return None
        return Job(job_id, job_type, row.payload, row.attempts, row.max_attempts, token)

    async def is_running(self, job_id: UUID, job_type: JobType) -> bool:
        async with self.engine.connect() as connection:
            return (
                await connection.execute(
                    text("""
                    SELECT EXISTS (
                        SELECT 1 FROM jobs WHERE id = :id AND type = :type AND status = 'running'
                    )
                """),
                    {"id": job_id, "type": job_type.value},
                )
            ).scalar_one()

    async def renew(self, job: Job) -> bool:
        async with self.engine.begin() as connection:
            result = await connection.execute(
                text("""
                    UPDATE jobs
                    SET lease_until = clock_timestamp() + make_interval(secs => :seconds)
                    WHERE id = :id AND lease_token = :token AND lease_until > clock_timestamp()
                """),
                {"id": job.id, "token": job.lease_token, "seconds": self.lease_seconds},
            )
            return result.rowcount == 1

    async def succeed(self, connection: AsyncConnection, job: Job, result: Any) -> bool:
        return await self._finish(connection, job, "succeeded", result=result)

    async def fail(self, job: Job, *, retry: bool) -> bool:
        delay = min(300, 2 ** min(job.attempts - 1, 9))
        status = "pending" if retry and job.attempts < job.max_attempts else "failed"
        async with self.engine.begin() as connection:
            return await self._finish(
                connection,
                job,
                status,
                error="retry_requested" if retry else "unhandled_error",
                delay=delay,
                unhandled=not retry,
            )

    async def _finish(
        self,
        connection: AsyncConnection,
        job: Job,
        status: str,
        *,
        result: Any = None,
        error: str | None = None,
        delay: int = 0,
        unhandled: bool = False,
    ) -> bool:
        updated = await connection.execute(
            text("""
                WITH finished AS (
                    UPDATE jobs
                    SET status = :status, lease_token = NULL, lease_until = NULL,
                        last_error = COALESCE(:error, last_error),
                        result = CAST(:result AS jsonb),
                        next_run_at = clock_timestamp() + make_interval(secs => :delay),
                        unhandled_errors = unhandled_errors + :unhandled
                    WHERE id = :id AND lease_token = :token AND lease_until > clock_timestamp()
                    RETURNING id, type, status, next_run_at
                ), scheduled AS (
                    INSERT INTO job_outbox (job_id, type, available_at)
                    SELECT id, type, next_run_at FROM finished WHERE status = 'pending'
                    ON CONFLICT (job_id) DO UPDATE
                    SET available_at = EXCLUDED.available_at, published_at = NULL
                )
                SELECT id FROM finished
            """),
            {
                "id": job.id,
                "token": job.lease_token,
                "status": status,
                "result": json.dumps(result, allow_nan=False) if status == "succeeded" else None,
                "error": error,
                "delay": delay,
                "unhandled": int(unhandled),
            },
        )
        return updated.scalar_one_or_none() is not None

    async def recover(self, *, limit: int = 100, republish_seconds: float = 60) -> int:
        """Reschedule due jobs after lost notifications and expire spent leases."""
        if limit < 1 or republish_seconds <= 0:
            raise ValueError("recovery limit and interval must be positive")
        async with self.engine.begin() as connection:
            result = await connection.execute(
                text("""
                    WITH due AS (
                        SELECT j.id, j.type, j.attempts, j.max_attempts
                        FROM jobs j LEFT JOIN job_outbox o ON o.job_id = j.id
                        WHERE ((j.status = 'pending' AND j.next_run_at <= clock_timestamp())
                            OR (j.status = 'running' AND j.lease_until <= clock_timestamp()))
                          AND (j.attempts = j.max_attempts OR o.job_id IS NULL
                            OR o.published_at <= clock_timestamp() - make_interval(secs => :interval))
                        ORDER BY CASE WHEN j.status = 'running' THEN j.lease_until
                                      ELSE j.next_run_at END, j.id
                        LIMIT :limit FOR UPDATE OF j SKIP LOCKED
                    ), exhausted AS (
                        UPDATE jobs j
                        SET status = 'failed', lease_until = NULL, lease_token = NULL,
                            last_error = 'lease_expired', unhandled_errors = unhandled_errors + 1
                        FROM due WHERE j.id = due.id AND due.attempts = due.max_attempts
                    ), rescheduled AS (
                        INSERT INTO job_outbox (job_id, type, available_at)
                        SELECT id, type, clock_timestamp() FROM due WHERE attempts < max_attempts
                        ON CONFLICT (job_id) DO UPDATE
                        SET published_at = NULL, available_at = EXCLUDED.available_at
                        WHERE job_outbox.published_at <=
                              clock_timestamp() - make_interval(secs => :interval)
                    )
                    SELECT count(*) FROM due
                """),
                {"limit": limit, "interval": republish_seconds},
            )
            return result.scalar_one()

    async def metrics(self) -> dict[str, int | float]:
        async with self.engine.connect() as connection:
            row = (
                await connection.execute(
                    text("""
                SELECT COALESCE(sum(greatest(attempts - 1, 0)), 0) AS retries_total,
                       COALESCE(sum(unhandled_errors), 0) AS unhandled_errors_total,
                       COALESCE(extract(epoch FROM clock_timestamp() -
                          min(created_at) FILTER (WHERE status IN ('pending', 'running'))),
                          0)::double precision AS oldest_job_age_seconds
                FROM jobs
            """)
                )
            ).one()
        return dict(row._mapping)
