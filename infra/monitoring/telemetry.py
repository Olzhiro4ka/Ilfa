"""Infrastructure-only instrumentation with bounded dimensions."""

import asyncio
import os
from time import sleep

from app.db.database import check_revision, engine
from app.ingestion.storage import S3Storage
from app.jobs import JobStore
from app.main import app as api
from fastapi import FastAPI, Request, Response
from prometheus_client import CONTENT_TYPE_LATEST, Histogram, generate_latest
from sqlalchemy import text

latency = Histogram(
    "ilfa_api_request_duration_seconds",
    "API request duration",
    buckets=(0.005, 0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1, 2.5, 5, 10),
)
exporter = FastAPI(openapi_url=None, docs_url=None, redoc_url=None)


@api.middleware("http")
async def observe(request: Request, call_next):
    if not request.url.path.startswith("/api/v1/"):
        return await call_next(request)
    with latency.time():
        return await call_next(request)


@api.middleware("http")
async def expose_metrics(request: Request, call_next):
    if request.method == "GET" and request.url.path == "/metrics":
        return Response(
            b"# TYPE ilfa_api_up gauge\nilfa_api_up 1\n" + generate_latest(),
            headers={"Content-Type": CONTENT_TYPE_LATEST},
        )
    return await call_next(request)


@exporter.get("/metrics")
async def database_metrics():
    database = engine()
    try:
        async with asyncio.timeout(5):
            async with database.connect() as connection:
                counts = (
                    await connection.execute(
                        text("""
                    SELECT
                        (SELECT count(*) FROM jobs
                         WHERE status IN ('pending', 'running')) AS queue_depth,
                        (SELECT count(*) FROM import_files
                         WHERE status = 'rejected') AS import_errors
                """)
                    )
                ).one()
            jobs = await JobStore(database).metrics()
    finally:
        await database.dispose()
    samples = {
        "queue_depth": counts.queue_depth,
        "import_errors": counts.import_errors,
        "oldest_job_age_seconds": jobs["oldest_job_age_seconds"],
        "job_retries_total": jobs["retries_total"],
    }
    return Response(
        "".join(
            f"# TYPE ilfa_{name} {'counter' if name.endswith('_total') else 'gauge'}\n"
            f"ilfa_{name} {value}\n"
            for name, value in samples.items()
        ),
        headers={"Content-Type": CONTENT_TYPE_LATEST},
    )


def create_bucket():
    s3 = S3Storage().client
    bucket = os.environ["ILFA_IMPORT_BUCKET"]
    for attempt in range(30):
        try:
            if not any(item["Name"] == bucket for item in s3.list_buckets()["Buckets"]):
                s3.create_bucket(Bucket=bucket)
            return
        except Exception as error:
            if attempt == 29:
                raise RuntimeError("S3 bucket initialization failed") from None
            if isinstance(error, s3.exceptions.BucketAlreadyOwnedByYou):
                return
            sleep(2)


def wait_for_dependencies():
    async def check():
        if not await asyncio.wait_for(check_revision(), timeout=4):
            raise SystemExit("Waiting for database revision")
        await asyncio.to_thread(
            S3Storage().client.head_bucket, Bucket=os.environ["ILFA_IMPORT_BUCKET"]
        )

    try:
        asyncio.run(check())
    except Exception:
        raise SystemExit("Waiting for database and bucket") from None
