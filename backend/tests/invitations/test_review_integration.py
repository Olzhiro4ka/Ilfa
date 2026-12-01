import asyncio
import os
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from threading import Barrier, Event
from uuid import uuid4

import pytest
from alembic.config import Config
from alembic.migration import MigrationContext
from alembic.operations import Operations
from alembic.script import ScriptDirectory
from fastapi.testclient import TestClient
from redis.asyncio import Redis
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine
from sqlalchemy.pool import NullPool

from app.invitations.service import refresh_calendar, refresh_patient, review_date
from app.jobs import JobStore, OutboxPublisher, Worker
from app.main import app
from app.messaging.api import database
from app.messaging.service import messaging_handlers

PATH = "/api/v1/invitations"


@pytest.fixture
def stand(monkeypatch):
    url = os.getenv("JOBS_TEST_DATABASE_URL")
    if not url:
        pytest.skip("Set JOBS_TEST_DATABASE_URL for invitation integration")
    schema = f"invitation_test_{uuid4().hex}"
    db = create_async_engine(
        url, poolclass=NullPool, connect_args={"server_settings": {"search_path": schema}},
    )

    def upgrade(connection):
        scripts = ScriptDirectory.from_config(Config("alembic.ini")).walk_revisions()
        with Operations.context(MigrationContext.configure(connection)):
            for script in reversed(list(scripts)):
                script.module.upgrade()

    async def prepare():
        async with db.begin() as connection:
            await connection.execute(text(f"CREATE SCHEMA {schema}"))
            await connection.run_sync(upgrade)

    async def cleanup():
        async with db.begin() as connection:
            await connection.execute(text(f"DROP SCHEMA {schema} CASCADE"))
        await db.dispose()

    async def connect():
        async with db.begin() as connection:
            yield connection

    monkeypatch.setenv("ILFA_PROXY_TOKEN", "x" * 32)
    monkeypatch.setenv("ILFA_LOCAL_SESSIONS", "1")
    monkeypatch.setenv("ILFA_PUBLIC_ORIGIN", "http://testserver")
    monkeypatch.setitem(app.dependency_overrides, database, connect)
    asyncio.run(prepare())
    try:
        yield db
    finally:
        asyncio.run(cleanup())


def login(client, employee):
    client.headers.update({"Authorization": "Bearer " + "x" * 32, "Origin": "http://testserver"})
    response = client.post("/api/v1/session/demo-login", json={"employee_id": employee})
    assert response.status_code == 200, response.text


async def add_visit(connection, patient, days):
    visit = uuid4()
    await connection.execute(text("""
        INSERT INTO visits (id, patient_id, source_system, visit_number_candidate, visit_date, revenue)
        VALUES (:visit, :patient, 'demo', :number, :date, 0)
    """), {
        "visit": visit, "patient": patient, "number": str(visit),
        "date": await review_date(connection) - timedelta(days=days),
    })
    return visit


async def add_patient(connection, days, *, consent=True):
    patient = uuid4()
    await connection.execute(text("""
        INSERT INTO patients (id, source_system, matching_name, surname, given_name)
        VALUES (:id, 'demo', :name, 'Учебный', 'Пациент')
    """), {"id": patient, "name": str(patient)})
    if consent:
        await connection.execute(text("""
            INSERT INTO messaging_consents (patient_id, granted, updated_by)
            VALUES (:id, true, 'integration')
        """), {"id": patient})
    if days is not None:
        await add_visit(connection, patient, days)
    return patient


def test_calendar_counts_only_known_eligible_visits(stand):
    async def scenario():
        async with stand.begin() as connection:
            today = await review_date(connection)
            at_boundary = await add_patient(connection, 180)
            before_boundary = await add_patient(connection, 179)
            await add_patient(connection, None)
            await add_patient(connection, 200, consent=False)
            assert await refresh_calendar(connection, today=today) == 3
            assert await refresh_calendar(connection, today=today) == 0
            assert (await connection.execute(text("""
                SELECT patient_id FROM invitation_reviews WHERE status = 'pending'
            """))).scalars().all() == [at_boundary]

            await refresh_calendar(connection, today=today + timedelta(days=1))
            assert set((await connection.execute(text("""
                SELECT patient_id FROM invitation_reviews WHERE status = 'pending'
            """))).scalars()) == {at_boundary, before_boundary}
            assert await connection.scalar(text("SELECT count(*) FROM job_outbox")) == 0

    asyncio.run(scenario())


def test_review_conflict_replay_and_worker_revalidation(stand):
    redis_url = os.getenv("JOBS_TEST_REDIS_URL")
    if not redis_url:
        pytest.skip("Set JOBS_TEST_REDIS_URL for invitation delivery integration")

    async def prepare():
        async with stand.begin() as connection:
            patient = await add_patient(connection, 210)
            await refresh_patient(connection, patient, today=await review_date(connection))
            return patient

    async def receive_late_history(patient):
        async with stand.begin() as connection:
            await add_visit(connection, patient, 190)
            await refresh_patient(connection, patient, today=await review_date(connection))

    async def consent_version(patient):
        async with stand.connect() as connection:
            value = await connection.scalar(text("""
                SELECT updated_at FROM messaging_consents WHERE patient_id = :patient
            """), {"patient": patient})
            return value.isoformat()

    async def message_count():
        async with stand.connect() as connection:
            return await connection.scalar(text("SELECT count(*) FROM messages"))

    async def drain(expected):
        stream = f"invitation-test:{uuid4()}"
        async with Redis.from_url(redis_url) as redis:
            try:
                assert await OutboxPublisher(stand, redis, stream=stream).publish() == expected
                worker = Worker(JobStore(stand), redis, messaging_handlers(), consumer="test", stream=stream)
                assert await worker.poll() == expected
                async with stand.connect() as connection:
                    jobs = (await connection.execute(text("""
                        SELECT id FROM jobs WHERE type = 'message.send' AND status = 'succeeded'
                    """))).scalars().all()
                    assert len(jobs) >= expected
                for job in jobs:
                    await redis.xadd(stream, {"job_id": str(job), "type": "message.send"})
                assert await worker.poll() == len(jobs)
            finally:
                await redis.delete(stream)

    def only_pending(client):
        response = client.get(PATH, params={"limit": 1})
        assert response.status_code == 200, response.text
        assert response.json()["total"] == 1
        assert "no-store" in response.headers["Cache-Control"]
        empty_page = client.get(PATH, params={"limit": 1, "offset": 9}).json()
        assert empty_page["total"] == 1 and empty_page["items"] == []
        return response.json()["items"][0]

    def action(client, draft):
        return client.post(f"{PATH}/{draft['id']}/approve", json={"revision": draft["revision"]})

    patient = asyncio.run(prepare())
    with TestClient(app) as primary, TestClient(app) as colleague:
        login(primary, "local-operator")
        login(colleague, "local-viewer")
        assert colleague.get(PATH).status_code == 403
        login(colleague, "local-colleague")
        old = only_pending(primary)
        assert old["reason"]["rule_id"] == "last-visit" and old["booking_status"] == "unknown"
        assert asyncio.run(message_count()) == 0
        asyncio.run(receive_late_history(patient))
        assert action(primary, old).status_code == 409
        current = only_pending(primary)
        assert current["id"] == old["id"] and current["revision"] > old["revision"]
        assert current["reason"]["fact_date"] > old["reason"]["fact_date"]
        with ThreadPoolExecutor(max_workers=2) as pool:
            results = [pool.submit(action, client, current) for client in (primary, colleague)]
            assert sorted(result.result().status_code for result in results) == [202, 409]
        winner = primary if results[0].result().status_code == 202 else colleague
        assert action(winner, current).status_code == 202
        assert asyncio.run(message_count()) == 1
        assert primary.get(f"{PATH}/{current['id']}").json()["status"] == "queued"
        consent = asyncio.run(consent_version(patient))
        response = primary.put(f"/api/v1/patients/{patient}/messaging-consent", json={
            "granted": False, "expected_updated_at": consent,
        })
        assert response.status_code == 200, response.text
        asyncio.run(drain(1))

        stopped = primary.get(f"{PATH}/{current['id']}").json()
        assert stopped["status"] == "stopped"
        assert "отозвано" in stopped["stop_reason"]
        assert stopped["text"] == current["text"]
        assert [entry["status"] for entry in stopped["history"]][-2:] == ["queued", "stopped"]

        asyncio.run(prepare())
        to_send = only_pending(primary)
        edited = "Здравствуйте! Предлагаем согласовать удобное время визита."
        response = primary.post(
            f"{PATH}/{to_send['id']}/approve", json={"revision": to_send["revision"], "text": edited},
        )
        assert response.status_code == 202, response.text
        asyncio.run(drain(1))
        sent = primary.get(f"{PATH}/{to_send['id']}").json()
        assert sent["text"] == edited
        assert sent["status"] in {"delivered", "failed", "unknown"}
        assert any(entry["status"] == sent["status"] for entry in sent["history"])
        assert primary.get(PATH, params={"status": "history"}).json()["total"] == 2

    async def assert_once():
        async with stand.connect() as connection:
            assert await connection.scalar(text("SELECT count(*) FROM demo_submissions")) == 1

    asyncio.run(assert_once())


def test_production_approval_without_delivery(stand, monkeypatch, tmp_path):
    from app.core import staff

    # Use the fixture's isolated search path for both the domain and staff transactions.
    monkeypatch.setattr(staff, "engine", lambda: stand.execution_options())
    temporary = tmp_path / "admin-password"
    monkeypatch.setattr(staff, "temporary_file", temporary)
    monkeypatch.setenv("ILFA_PRODUCTION", "1")
    monkeypatch.setenv("ILFA_MODEL_STORE", str(tmp_path))

    async def initialize():
        await asyncio.gather(staff.bootstrap(), staff.bootstrap())
        async with stand.begin() as conn:
            assert await conn.scalar(text("SELECT count(*) FROM staff_accounts")) == 1
            patient = await add_patient(conn, 210)
            await refresh_patient(conn, patient, today=await review_date(conn))
            assert await conn.scalar(text("SELECT count(*) FROM invitation_reviews")) == 1

    asyncio.run(initialize())
    assert temporary.stat().st_mode & 0o777 == 0o600

    headers = {"Authorization": "Bearer " + "x" * 32, "Origin": "http://testserver"}
    admin = TestClient(app, headers=headers)
    operator = TestClient(app, headers=headers)
    viewer = TestClient(app, headers=headers)
    api = "/api/v1"

    def sign_in(client, login, password):
        return client.post(f"{api}/session/login", json={"login": login, "password": password})

    def permanent(client, login, password):
        assert sign_in(client, login, password).status_code == 200
        assert client.get(f"{api}/staff").status_code == 403
        assert client.post(f"{api}/session/password", json={
            "current_password": password, "password": "Synthetic permanent password",
        }).status_code == 200
        assert sign_in(client, login, "Synthetic permanent password").status_code == 200

    assert admin.post(f"{api}/session/demo-login", json={"employee_id": "local-operator"}).status_code == 404
    permanent(admin, "admin", temporary.read_text().strip())
    assert not temporary.exists()
    admin_id = admin.get(f"{api}/session").json()["employee_id"]
    assert admin.patch(f"{api}/staff/{admin_id}", json={"role": "viewer", "blocked": False}).status_code == 409
    for client, role in [(operator, "operator"), (viewer, "viewer")]:
        created = admin.post(f"{api}/staff", json={"login": role, "role": role})
        assert created.status_code == 201, created.text
        permanent(client, role, created.json()["temporary_password"])

    async def throttle():
        async with stand.begin() as conn:
            await conn.execute(text("""
                INSERT INTO staff_login_attempts (login_hash)
                SELECT :login FROM generate_series(1, 15)
            """), {"login": staff.token_hash("unknown-login")})

    asyncio.run(throttle())
    assert sign_in(TestClient(app, headers=headers), "unknown-login", "wrong").status_code == 429
    assert sign_in(TestClient(app, headers=headers), "viewer", "Synthetic permanent password").status_code == 200

    ready, resume = Barrier(3), Event()
    verify_password = staff.verified

    async def paused_verification(encoded, password):
        await asyncio.to_thread(ready.wait, 5)
        assert await asyncio.to_thread(resume.wait, 5)
        return await verify_password(encoded, password)

    with monkeypatch.context() as patch, ThreadPoolExecutor(max_workers=2) as pool:
        patch.setattr(staff, "verified", paused_verification)
        requests = [
            pool.submit(sign_in, TestClient(app, headers=headers), f"unknown-{index}", "wrong")
            for index in range(2)
        ]
        try:
            ready.wait(5)
            assert sign_in(TestClient(app, headers=headers), "third", "wrong").status_code == 429
            result = admin.patch(f"{api}/staff/{admin_id}", json={"role": "viewer", "blocked": False})
            assert result.status_code == 409
        finally:
            resume.set()
        assert [pending.result(5).status_code for pending in requests] == [401, 401]

    invites = operator.get(PATH)
    assert invites.status_code == 200, invites.text
    item = invites.json()["items"][0]
    assert item["booking_status"] == "unknown"
    assert viewer.get(PATH).status_code == 403
    draft = operator.post(f"{PATH}/{item['id']}/approve", json={"revision": item["revision"]})
    assert draft.status_code == 202, draft.text
    assert draft.json()["status"] == "approved"
    assert operator.post(f"{PATH}/{item['id']}/approve", json={"revision": item["revision"]}).status_code == 202

    journal = admin.get(f"{api}/staff-audit", params={"action": "invitation.approve"})
    assert journal.status_code == 200, journal.text
    entry, = journal.json()
    assert entry["login"] == "operator"
    assert entry["request_id"]
    assert viewer.get(f"{api}/staff-audit").status_code == 403
    employee = entry["actor"]
    assert admin.patch(f"{api}/staff/{employee}", json={"role": "operator", "blocked": True}).status_code == 200
    assert operator.get(f"{api}/session").status_code == 401

    async def states():
        async with stand.begin() as conn:
            # Simulate an approval prepared before the template changed.
            await conn.execute(text("""
                UPDATE invitation_reviews SET fingerprint = 'previous-template' WHERE id = :id
            """), {"id": item["id"]})
            stale = uuid4()
            patient = await conn.scalar(text("""
                INSERT INTO invitation_reviews (id, patient_id, status, draft, fingerprint)
                SELECT :stale, patient_id, 'pending', draft, 'stale'
                FROM invitation_reviews WHERE id = :id RETURNING patient_id
            """), {"stale": stale, "id": item["id"]})
            await refresh_patient(conn, patient, today=await review_date(conn))
            assert await conn.scalar(text("""
                SELECT status FROM invitation_reviews WHERE id = :stale
            """), {"stale": stale}) == "stopped"
            assert await conn.scalar(text("SELECT count(*) FROM messages")) == 0
            assert await conn.scalar(text("SELECT count(*) FROM job_outbox")) == 0

    asyncio.run(states())
