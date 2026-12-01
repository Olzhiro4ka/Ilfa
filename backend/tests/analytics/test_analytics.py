import asyncio
import os
from datetime import date
from uuid import UUID, uuid4

import pytest
from alembic.config import Config
from alembic.operations import Operations
from alembic.runtime.migration import MigrationContext
from alembic.script import ScriptDirectory
from fastapi.testclient import TestClient
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine
from sqlalchemy.pool import NullPool

from app.analytics import refresh as analytics
from app.analytics.api import connect
from app.jobs import JobStore, JobType, RetryJob, enqueue
from app.main import app
from app.messaging.api import database as messaging_database

PATIENT = UUID(int=100)
OTHER = UUID(int=200)


async def insert_visit(connection, number, day, revenue, patient=PATIENT, service="Консультация"):
    from decimal import Decimal

    await connection.execute(
        text("""
            INSERT INTO visits (id, patient_id, source_system, visit_date,
                                visit_number_candidate, revenue)
            VALUES (:visit, :patient, 'synthetic', :day, :number, :revenue)
        """),
        {
            "visit": UUID(int=number),
            "patient": patient,
            "day": date.fromisoformat(day),
            "number": str(number),
            "revenue": Decimal(revenue),
        },
    )
    await connection.execute(
        text("""
            INSERT INTO visit_services (visit_id, line_number, name, doctor, quantity,
                                        unit_price, amount)
            VALUES (:visit, 1, :service, 'Демо', 1, :revenue, :revenue)
        """),
        {"visit": UUID(int=number), "service": service, "revenue": Decimal(revenue)},
    )


@pytest.fixture
def integration(monkeypatch):
    url = os.getenv("ANALYTICS_TEST_DATABASE_URL")
    if not url:
        pytest.skip("Set ANALYTICS_TEST_DATABASE_URL for PostgreSQL and dbt integration")
    namespace = f"analytics_test_{uuid4().hex}"
    admin = create_async_engine(url, poolclass=NullPool)
    database = create_async_engine(
        url,
        poolclass=NullPool,
        connect_args={"server_settings": {"search_path": namespace}},
    )

    def migrate(connection, upgrade):
        scripts = list(ScriptDirectory.from_config(Config("alembic.ini")).walk_revisions())
        with Operations.context(MigrationContext.configure(connection)):
            if upgrade:
                for script in reversed(scripts):
                    script.module.upgrade()
            else:
                scripts[0].module.downgrade()

    async def prepare():
        async with admin.begin() as connection:
            await connection.execute(text(f"CREATE SCHEMA {namespace}"))
        async with database.begin() as connection:
            await connection.run_sync(migrate, True)

    async def cleanup():
        async with database.begin() as connection:
            await connection.run_sync(migrate, False)
        async with admin.begin() as connection:
            await connection.execute(text(f"DROP SCHEMA {namespace} CASCADE"))

    async def test_connection():
        async with database.connect() as connection:
            yield connection

    async def test_mutation():
        async with database.begin() as connection:
            yield connection

    asyncio.run(prepare())
    monkeypatch.setitem(app.dependency_overrides, connect, test_connection)
    monkeypatch.setitem(app.dependency_overrides, messaging_database, test_mutation)
    token = "a" * 32
    monkeypatch.setenv("ILFA_PROXY_TOKEN", token)
    with TestClient(
        app, headers={"Authorization": f"Bearer {token}", "X-Ilfa-Role": "operator", "X-Ilfa-User": "operator-demo"}
    ) as api:
        yield database, api
    asyncio.run(cleanup())


def test_publication_segments_cohorts_and_failure(integration, monkeypatch):
    database, api = integration

    async def publish(day):
        async with database.begin() as connection:
            return await analytics.refresh(connection, database, as_of_date=date.fromisoformat(day))

    assert api.get("/api/v1/overview").json()["snapshot"] is None
    assert api.get("/api/v1/patients").json()["items"] == []
    assert api.get("/api/v1/segments").json()["items"] == []
    assert api.get(f"/api/v1/patients/{PATIENT}").status_code == 404
    asyncio.run(publish("2025-02-01"))
    assert api.get("/api/v1/overview").json()["visits_daily"] == []

    async def seed():
        async with database.begin() as connection:
            for patient in (PATIENT, OTHER):
                await connection.execute(
                    text("""
                        INSERT INTO patients (id, source_system, matching_name, surname, given_name)
                        VALUES (:id, 'synthetic', :name, 'Демо', 'Пациент')
                    """),
                    {"id": patient, "name": str(patient)},
                )
            await insert_visit(connection, 1, "2025-01-20", "15000.50")
            await insert_visit(connection, 2, "2025-02-03", "5000.00", service="Осмотр")
            await insert_visit(connection, 3, "2025-04-15", "200.30", OTHER)

    asyncio.run(seed())
    first = asyncio.run(publish("2025-02-10"))
    overview = api.get("/api/v1/overview").json()
    assert overview["snapshot"]["version"] == first["version"]
    assert overview["snapshot"]["source_captured_at"] <= overview["snapshot"]["published_at"]
    assert overview["revenue"] == "20000.50"
    assert overview["ltv_cohorts"] == []
    detail = api.get(f"/api/v1/patients/{PATIENT}?limit=1").json()
    assert detail["visits"]["total"] == 2
    assert detail["visits"]["items"][0]["services"] == [{"name": "Осмотр", "doctor": "Демо"}]
    assert detail["typical_interval_days"] is None
    assert detail["contacts"][0]["due_date"] == "2025-08-02"
    assert detail["possible_unfinished_stage"] is None
    assert detail["monetary"] == "20000.50"
    assert detail["memberships"] == [
        {"segment_id": "new", "reason_code": "FIRST_VISIT_WITHIN_30_DAYS"},
        {"segment_id": "repeat_high_revenue", "reason_code": "REPEAT_AND_REVENUE_AT_LEAST_20000"},
    ]

    monkeypatch.setenv("ILFA_PUBLIC_ORIGIN", "http://testserver")
    consent = api.put(
        f"/api/v1/patients/{PATIENT}/messaging-consent",
        json={"granted": True}, headers={"Origin": "http://testserver"},
    )
    assert consent.status_code == 200, consent.text
    assert api.get("/api/v1/invitations").json()["total"] == 0
    asyncio.run(publish("2025-10-15"))
    due = api.get("/api/v1/invitations").json()
    assert due["total"] == 1
    assert due["items"][0]["reason"]["due_date"] == "2025-08-02"
    asyncio.run(publish("2025-10-15"))
    repeated = api.get("/api/v1/invitations").json()
    assert repeated["total"] == 1
    assert repeated["items"][0]["id"] == due["items"][0]["id"]
    assert repeated["items"][0]["revision"] == due["items"][0]["revision"]

    absent = api.get("/api/v1/patients?segment_id=long_absent&limit=1").json()
    assert absent["total"] == 2
    overview = api.get("/api/v1/overview").json()
    assert overview["revenue"] == "20200.80"
    assert overview["ltv_cohorts"][0] == {
        "cohort_month": "2025-01-01",
        "as_of_date": "2025-10-15",
        "horizon_days": 90,
        "cohort_size": 1,
        "revenue": "20000.50",
        "revenue_per_patient": "20000.50",
    }
    assert overview["visits_monthly"][0]["revenue"] == "15000.50"
    assert overview["service_revenue"][0]["revenue"] == "15200.80"

    original_build = analytics.build

    async def import_during_build(database, schema, **kwargs):
        async with database.begin() as connection:
            await insert_visit(connection, 4, "2024-12-25", "17.00", service="Начало")
            await connection.execute(
                text("INSERT INTO analytics_service_stages VALUES ('Начало', 'Завершение')")
            )
            await enqueue(connection, JobType.ANALYTICS_REFRESH, {"import_id": str(uuid4())})
        async with database.begin() as connection:
            with pytest.raises(RetryJob):
                await analytics.refresh(connection, database)
        await original_build(database, schema, **kwargs)

    monkeypatch.setattr(analytics, "build", import_during_build)
    asyncio.run(publish("2025-10-16"))
    assert api.get("/api/v1/overview").json()["revenue"] == "20200.80"
    monkeypatch.setattr(analytics, "build", original_build)

    async def drain_late_import():
        store = JobStore(database)
        async with database.connect() as connection:
            job_id = await connection.scalar(
                text("SELECT id FROM jobs WHERE type = 'analytics.refresh'")
            )
        job = await store.claim(job_id, JobType.ANALYTICS_REFRESH)
        handler = analytics.analytics_handlers(store)[JobType.ANALYTICS_REFRESH]
        async with database.begin() as connection:
            result = await handler(connection, job)
            assert await store.succeed(connection, job, result)

    asyncio.run(drain_late_import())
    published = api.get("/api/v1/overview").json()
    assert published["revenue"] == "20217.80"
    assert published["ltv_cohorts"][0]["cohort_month"] == "2024-12-01"
    assert published["ltv_cohorts"][0]["revenue"] == "20017.50"
    assert api.get(f"/api/v1/patients/{PATIENT}").json()["possible_unfinished_stage"] is True

    async def corrupt_source():
        async with database.begin() as connection:
            await connection.execute(text("UPDATE visits SET revenue = revenue + 1"))
        with pytest.raises(RetryJob):
            await publish("2025-10-17")
        await analytics.schedule_daily(database)
        await analytics.schedule_daily(database)
        async with database.connect() as connection:
            assert await connection.scalar(text("SELECT count(*) FROM analytics_daily")) == 1

    asyncio.run(corrupt_source())
    assert api.get("/api/v1/overview").json() == published
