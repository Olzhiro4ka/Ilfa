import asyncio
import json
import os
from datetime import date, timedelta
from decimal import Decimal
from pathlib import Path
from uuid import UUID, uuid4

import pytest
from alembic.config import Config
from fastapi.testclient import TestClient
from moto.server import ThreadedMotoServer
from redis.asyncio import Redis
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import create_async_engine
from sqlalchemy.pool import NullPool

from app.ingestion.__main__ import upload_directory
from app.ingestion.api import import_service
from app.ingestion.service import ImportService, Upload
from app.ingestion.storage import S3Storage
from app.ingestion.worker import ImportWorker
from app.ingestion.xls import InvalidCard, parse_card
from app.invitations.service import refresh_patient, refresh_reviews, review_date
from app.jobs import JobStore, JobType, OutboxPublisher, Worker
from app.main import app

FIXTURES = Path(__file__).resolve().parents[3] / "tests/fixtures/synthetic"


@pytest.mark.parametrize(
    "name,fixture", json.loads((FIXTURES / "expected.json").read_text())["files"].items()
)
def test_a01_contract(name, fixture):
    data = (FIXTURES / name).read_bytes()
    if "error" in fixture:
        with pytest.raises(InvalidCard, match=fixture["error"]):
            parse_card(data)
        return
    card = parse_card(data)
    expected = fixture["expected"]
    assert card.number == expected["visit_number_candidate"]
    assert str(card.visit_date) == expected["visit_date"]
    assert card.patient_key == expected["patient"]["matching_name"].casefold()
    assert card.revenue == Decimal(expected["revenue"])
    assert len(card.services) == len(expected["services"])
    for actual, line in zip(card.services, expected["services"], strict=True):
        assert actual.name == line["name"]
        assert actual.doctor == line["doctor"]
        assert actual.quantity == Decimal(line["quantity"])
        assert actual.unit_price == Decimal(line["unit_price"])
        assert actual.amount == Decimal(line["amount"])


@pytest.fixture
def integration(monkeypatch):
    db_url = os.getenv("INGESTION_TEST_DATABASE_URL") or os.getenv("JOBS_TEST_DATABASE_URL")
    redis_url = os.getenv("JOBS_TEST_REDIS_URL")
    if not db_url or not redis_url:
        pytest.skip("PostgreSQL and Redis integration endpoints required")
    schema = f"ingestion_{uuid4().hex}"
    admin = create_async_engine(db_url, poolclass=NullPool)
    database = create_async_engine(
        db_url,
        connect_args={"server_settings": {"search_path": schema}},
        poolclass=NullPool,
        hide_parameters=True,
    )
    config = Config("alembic.ini")

    # Run Alembic on a connection already scoped to the test schema.
    def migrate(connection):
        from alembic.operations import Operations
        from alembic.runtime.migration import MigrationContext
        from alembic.script import ScriptDirectory

        scripts = ScriptDirectory.from_config(config)
        with Operations.context(MigrationContext.configure(connection)):
            for revision in reversed(list(scripts.walk_revisions())):
                revision.module.upgrade()

    async def prepare():
        async with admin.begin() as connection:
            await connection.execute(text(f"CREATE SCHEMA {schema}"))
        async with database.begin() as connection:
            await connection.run_sync(migrate)

    asyncio.run(prepare())
    s3 = ThreadedMotoServer(ip_address="127.0.0.1", port=0, verbose=False)
    s3.start()
    host, port = s3.get_host_and_port()
    monkeypatch.setenv("ILFA_S3_ENDPOINT_URL", f"http://{host}:{port}")
    monkeypatch.setenv("ILFA_IMPORT_BUCKET", f"ingestion-{uuid4().hex}")
    monkeypatch.setenv("AWS_ACCESS_KEY_ID", "testing")
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", "testing")
    monkeypatch.setenv("AWS_DEFAULT_REGION", "us-east-1")
    storage = S3Storage()
    storage.client.create_bucket(Bucket=storage.bucket)
    try:
        yield ImportService(database, storage), redis_url, f"ingestion:{schema}"
    finally:
        asyncio.run(database.dispose())
        s3.stop()

        async def drop():
            async with admin.begin() as connection:
                await connection.execute(text(f"DROP SCHEMA {schema} CASCADE"))
            await admin.dispose()

        asyncio.run(drop())


def test_api_cli_and_worker(integration, monkeypatch, tmp_path):
    service, redis_url, stream = integration
    app.dependency_overrides[import_service] = lambda: service
    monkeypatch.setenv("ILFA_PROXY_TOKEN", "test" * 10)
    monkeypatch.setenv("ILFA_PUBLIC_ORIGIN", "http://testserver")
    headers = {
        "Authorization": "Bearer " + "test" * 10,
        "X-Ilfa-Role": "operator",
        "Origin": "http://testserver",
    }
    try:
        client = TestClient(app, headers=headers)
        response = client.post("/api/v1/imports")
        assert response.status_code == 201
        batch = response.json()["import_id"]
        url = f"/api/v1/imports/{batch}"
        viewer = {"X-Ilfa-Role": "viewer"}
        assert client.post(f"{url}/finalize", headers=viewer).status_code == 403
        for names in (("normal.xls", "corrupted.xls"), ("multiple_services.xls",)):
            response = client.post(
                f"{url}/files",
                files=[("files", (name, (FIXTURES / name).read_bytes())) for name in names],
            )
            assert response.status_code == 201
        assert (
            client.post(f"{url}/files", files={"files": ("wrong.xls", b"not BIFF")}).json()[0][
                "reason_code"
            ]
            == "XLS_UNSUPPORTED_FORMAT"
        )
        assert client.get(f"{url}/files?limit=1&offset=4").json() == {
            "items": [],
            "total": 4,
            "limit": 1,
            "offset": 4,
        }
        assert client.post(f"{url}/finalize").status_code == 202
        assert client.post(f"{url}/finalize").status_code == 202
        assert (
            client.post(f"{url}/files", files={"files": ("wrong.xls", b"bad")}).status_code == 409
        )

        async def verify():
            async with Redis.from_url(redis_url) as redis:
                store = JobStore(service.engine)
                importer = ImportWorker(service)

                async def refresh(connection, job):
                    return {"ok": True}

                publisher = OutboxPublisher(service.engine, redis, stream=stream)
                worker = Worker(
                    store,
                    redis,
                    {
                        JobType.IMPORT_FILE: importer.handle,
                        JobType.ANALYTICS_REFRESH: refresh,
                    },
                    consumer="test",
                    stream=stream,
                )
                try:
                    assert await publisher.publish() == 3
                    assert await worker.poll() == 3
                    assert (await service.get(UUID(batch)))["status"] == "data_saved"
                    assert await publisher.publish() == 1
                    assert await worker.poll() == 1
                    await importer.reconcile()
                    assert (await service.get(UUID(batch)))["status"] == "completed_with_errors"
                    result = await service.report(UUID(batch))
                    assert result == {
                        "counts": {
                            "pending": 0,
                            "imported": 2,
                            "duplicate": 0,
                            "rejected": 2,
                            "needs_review": 0,
                        },
                        "reason_counts": {"XLS_CORRUPT": 1, "XLS_UNSUPPORTED_FORMAT": 1},
                    }
                    assert await totals(service) == (2, Decimal("3120.00"))
                    for name in ("normal.xls", "multiple_services.xls", "corrupted.xls"):
                        (tmp_path / name).write_bytes((FIXTURES / name).read_bytes())
                    repeated = await upload_directory(service, tmp_path, 1)
                    assert await publisher.publish() == 3
                    assert await worker.poll() == 3
                    assert (await service.report(repeated))["counts"]["duplicate"] == 3
                    assert await totals(service) == (2, Decimal("3120.00"))

                    late = await service.create("cli")
                    await service.upload(
                        late, [Upload("late_visit.xls", (FIXTURES / "late_visit.xls").read_bytes())]
                    )
                    await service.finalize(late)
                    assert await publisher.publish() == 2
                    assert await worker.poll() == 2
                    assert await totals(service) == (3, Decimal("4320.00"))
                    async with service.engine.connect() as connection:
                        assert await connection.scalar(
                            text("SELECT min(visit_date) FROM visits")
                        ) == date(2025, 1, 5)
                finally:
                    await redis.delete(stream)

        asyncio.run(verify())
        progress = client.get(url).json()
        assert progress["analytics_state"] == "ready"
        assert progress["imported"] == 2
        assert client.get("/api/v1/imports?limit=2").json()["total"] == 3
        assert client.get(f"{url}/report").json()["reason_counts"]["XLS_CORRUPT"] == 1
    finally:
        app.dependency_overrides.clear()


async def totals(service):
    async with service.engine.connect() as connection:
        row = (
            await connection.execute(text("SELECT count(*), coalesce(sum(revenue), 0) FROM visits"))
        ).one()
        return tuple(row)


def test_rollback_recovery_and_orphan_cleanup(integration):
    service, redis_url, stream = integration

    async def verify():
        content = (FIXTURES / "normal.xls").read_bytes()
        batch = await service.create("api")
        async with service.engine.begin() as connection:
            await connection.execute(
                text("""
                ALTER TABLE import_files ADD CONSTRAINT block_attachments CHECK (object_key IS NULL)
            """)
            )
        with pytest.raises(IntegrityError, match="block_attachments"):
            await service.upload(batch, [Upload("normal.xls", content)])
        assert (await service.get(batch))["total"] == 0
        async with service.engine.begin() as connection:
            await connection.execute(
                text("""
                UPDATE import_upload_reservations SET expires_at = now()
            """)
            )
            await connection.execute(
                text("""
                ALTER TABLE import_files DROP CONSTRAINT block_attachments
            """)
            )
        objects = service.storage.client.list_objects_v2(Bucket=service.storage.bucket)
        assert objects["KeyCount"] == 1
        assert await service.sweep() == 1
        assert (
            service.storage.client.list_objects_v2(Bucket=service.storage.bucket)["KeyCount"] == 0
        )

        await service.upload(batch, [Upload("normal.xls", content)])
        await service.finalize(batch)
        store = JobStore(service.engine)
        importer = ImportWorker(service)
        async with Redis.from_url(redis_url) as redis:
            publisher = OutboxPublisher(service.engine, redis, stream=stream)

            async def retry_after_write(connection, job):
                from app.jobs import RetryJob

                await importer.handle(connection, job)
                raise RetryJob

            worker = Worker(
                store,
                redis,
                {JobType.IMPORT_FILE: retry_after_write},
                consumer="test",
                stream=stream,
            )
            try:
                assert await publisher.publish() == 1
                assert await worker.poll() == 1
                assert await totals(service) == (0, Decimal(0))
                assert (await service.get(batch))["pending"] == 1
                async with service.engine.begin() as connection:
                    key = await connection.scalar(text("SELECT object_key FROM import_files"))
                    await connection.execute(text("UPDATE jobs SET next_run_at = now()"))
                    await connection.execute(text("UPDATE job_outbox SET available_at = now()"))
                await service.storage.put(key, b"damaged on retry")
                worker.handlers[JobType.IMPORT_FILE] = importer.handle
                assert await publisher.publish() == 1
                assert await worker.poll() == 1
                assert await totals(service) == (0, Decimal(0))
                assert (await service.report(batch))["reason_counts"] == {"XLS_OBJECT_INTEGRITY": 1}
                assert (await service.get(batch))["status"] == "data_saved"
            finally:
                await redis.delete(stream)

    asyncio.run(verify())


def corrected_card(
    line=("Демо консультация", "Демо врач", 1, 1200, 850),
    *,
    number=900001,
    visit_date="10.02.2025",
):
    import io

    import xlwt

    book = xlwt.Workbook()
    sheet = book.add_sheet("Карточка")
    fields = (
        ("№", number),
        ("Дата визита", visit_date),
        ("Фамилия", "Тестовый"),
        ("Имя", "Пациент"),
        ("Товары и услуги", ""),
        ("Наименование", "Врач", "Количество", "Цена", "Сумма"),
        line,
    )
    for row, cells in enumerate(fields):
        for column, value in enumerate(cells):
            sheet.write(row, column, value)
    output = io.BytesIO()
    book.save(output)
    return output.getvalue()


def test_valid_header_without_services_is_a_visit():
    visit = parse_card(corrected_card(()))
    assert visit.services == []
    assert visit.visit_date == date(2025, 2, 10)
    assert visit.revenue == Decimal("0.00")


def test_partially_filled_service_is_rejected():
    with pytest.raises(InvalidCard, match="XLS_INVALID_SERVICE_ROW"):
        parse_card(corrected_card(("Демо консультация",)))


def test_retry_legacy_empty_service_rejection(integration):
    import hashlib

    service, redis_url, stream = integration
    content = corrected_card(())

    async def verify():
        async with service.engine.begin() as connection:
            await connection.execute(text("""
                INSERT INTO import_source_files (id, source_system, sha256, status, reason_code)
                VALUES (:id, 'ilfa_xls', :digest, 'rejected', 'XLS_REQUIRED_FIELD_MISSING')
            """), {"id": uuid4(), "digest": hashlib.sha256(content).hexdigest()})
        importer = ImportWorker(service)
        async with Redis.from_url(redis_url) as redis:
            publisher = OutboxPublisher(service.engine, redis, stream=stream)
            worker = Worker(JobStore(service.engine), redis, {JobType.IMPORT_FILE: importer.handle},
                            consumer="test", stream=stream)
            try:
                for expected in ("imported", "duplicate"):
                    batch = await service.create("cli")
                    await service.upload(batch, [Upload("900001.xls", content)])
                    await service.finalize(batch)
                    await publisher.publish()
                    await worker.poll()
                    assert (await service.get(batch))[expected] == 1
                assert await totals(service) == (1, Decimal("0"))
            finally:
                await redis.delete(stream)

    asyncio.run(verify())


@pytest.mark.parametrize("confirmed", [False, True])
def test_correction_preserves_provenance(integration, confirmed):
    service, redis_url, stream = integration

    async def verify():
        importer = ImportWorker(service, confirmed_visit_key=confirmed)

        async def refresh(connection, job):
            return {"ok": True}

        async with Redis.from_url(redis_url) as redis:
            publisher = OutboxPublisher(service.engine, redis, stream=stream)
            worker = Worker(
                JobStore(service.engine),
                redis,
                {
                    JobType.IMPORT_FILE: importer.handle,
                    JobType.ANALYTICS_REFRESH: refresh,
                },
                consumer="test",
                stream=stream,
            )
            try:
                for content in ((FIXTURES / "normal.xls").read_bytes(), corrected_card()):
                    batch = await service.create("cli")
                    await service.upload(batch, [Upload("900001.xls", content)])
                    await service.finalize(batch)
                    await publisher.publish()
                    await worker.poll()
                report = await service.report(batch)
                if confirmed:
                    assert report["counts"]["imported"] == 1
                else:
                    assert report["reason_counts"] == {"XLS_UNCONFIRMED_VISIT_KEY": 1}
                async with service.engine.connect() as connection:
                    rows = (
                        await connection.execute(
                            text("""
                        SELECT f.visit_id, f.status, f.id = v.current_source_file_id AS current,
                               v.external_visit_id, s.amount
                        FROM import_source_files f
                        LEFT JOIN visits v ON v.id = f.visit_id
                        LEFT JOIN visit_services s ON s.visit_id = v.id
                        ORDER BY current NULLS LAST
                    """)
                        )
                    ).all()
                assert len(rows) == 2
                if confirmed:
                    assert rows[0].visit_id == rows[1].visit_id
                    assert [row.current for row in rows] == [False, True]
                    assert rows[1].external_visit_id == "900001"
                    assert rows[1].amount == Decimal("850.00")
                    assert await totals(service) == (1, Decimal("850.00"))
                else:
                    assert rows[0].external_visit_id is None
                    assert rows[1].status == "needs_review"
                    assert await totals(service) == (1, Decimal("1200.00"))
            finally:
                await redis.delete(stream)

    asyncio.run(verify())


def test_import_refreshes_invitation_for_no_service_visit_and_corrected_history(integration):
    service, redis_url, stream = integration
    importer = ImportWorker(service, confirmed_visit_key=True)

    async def scenario():
        async with service.engine.connect() as connection:
            today = await review_date(connection)

        snapshots = []

        async def analytics(connection, job):
            from app.analytics.refresh import snapshot_schema

            version = uuid4()
            schema = snapshot_schema(version)
            snapshots.append(schema)
            await connection.execute(text(f"CREATE SCHEMA {schema}"))
            await connection.execute(text(f"""
                CREATE TABLE {schema}.stg_visits AS
                SELECT id AS visit_id, patient_id, visit_date FROM visits
            """))
            await connection.execute(text(f"""
                CREATE TABLE {schema}.stg_visit_services AS
                SELECT visit_id, name AS service_name FROM visit_services
            """))
            await connection.execute(text(
                "INSERT INTO analytics_snapshot_versions VALUES (:version)"
            ), {"version": version})
            await connection.execute(text("""
                INSERT INTO analytics_snapshot (version, as_of_date, source_captured_at, published_at)
                VALUES (:version, :today, now(), now())
                ON CONFLICT (singleton) DO UPDATE SET version = excluded.version
            """), {"version": version, "today": today})
            await refresh_reviews(connection)
            return {"ok": True}

        async with Redis.from_url(redis_url) as redis:
            publisher = OutboxPublisher(service.engine, redis, stream=stream)
            worker = Worker(
                JobStore(service.engine), redis,
                {JobType.IMPORT_FILE: importer.handle, JobType.ANALYTICS_REFRESH: analytics},
                consumer="test", stream=stream,
            )

            async def upload(number, days, *, hygiene=False):
                line = ("Профессиональная гигиена полости рта", "Демо врач", 1, 1200, 1200)
                content = corrected_card(
                    line if hygiene else (), number=number,
                    visit_date=(today - timedelta(days=days)).strftime("%d.%m.%Y"),
                )
                batch = await service.create("cli")
                await service.upload(batch, [Upload(f"{number}.xls", content)])
                await service.finalize(batch)
                count = await publisher.publish()
                assert count > 0
                assert await worker.poll() == count
                analytics_jobs = await publisher.publish()
                if analytics_jobs:
                    assert await worker.poll() == analytics_jobs
                assert (await service.report(batch))["counts"]["imported"] == 1

            async def pending():
                async with service.engine.connect() as connection:
                    return (await connection.execute(text("""
                        SELECT id, revision, draft FROM invitation_reviews WHERE status = 'pending'
                    """))).mappings().one_or_none()

            try:
                await upload(900001, 240, hygiene=True)
                async with service.engine.begin() as connection:
                    patient = await connection.scalar(text("SELECT id FROM patients"))
                    await connection.execute(text("""
                        INSERT INTO messaging_consents (patient_id, granted, updated_by)
                        VALUES (:patient, true, 'integration')
                    """), {"patient": patient})
                    await refresh_patient(connection, patient)
                initial = await pending()
                assert initial["draft"]["reason"]["rule_id"] == "hygiene"

                await upload(900002, 200)
                late_history = await pending()
                assert late_history["id"] == initial["id"]
                assert late_history["revision"] > initial["revision"]
                assert late_history["draft"]["reason"] == initial["draft"]["reason"]
                assert late_history["draft"]["alternatives"][0]["fact_date"] == str(
                    today - timedelta(days=200),
                )

                await upload(900003, 100, hygiene=True)
                assert await pending() is None
                await upload(900003, 100)
                after_correction = await pending()
                assert after_correction["draft"]["reason"] == initial["draft"]["reason"]
                assert after_correction["draft"]["alternatives"] == []
                async with service.engine.connect() as connection:
                    assert await connection.scalar(text("SELECT count(*) FROM messages")) == 0
            finally:
                await redis.delete(stream)
                async with service.engine.begin() as connection:
                    for schema in snapshots:
                        await connection.execute(text(f"DROP SCHEMA IF EXISTS {schema} CASCADE"))

    asyncio.run(scenario())
