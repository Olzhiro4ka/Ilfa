import asyncio
import os
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, date, datetime, timedelta
from uuid import UUID, uuid4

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

from app.analytics.refresh import snapshot_schema
from app.jobs import Job, JobStore, JobType, OutboxPublisher, Worker
from app.main import app
from app.messaging.api import database
from app.messaging.provider import TRANSITIONS, DemoProvider, Status
from app.messaging.service import messaging_handlers
from app.messaging.templates import active_template, render

TODAY = date.today()
PROVIDER_TOKEN = "p" * 32


def test_demo_outcomes_and_template():
    provider = DemoProvider()
    submitted = datetime.now(UTC)
    expected = [
        [Status.ACCEPTED, Status.DELIVERED],
        [Status.FAILED],
        [Status.UNKNOWN],
        [Status.ACCEPTED, Status.DELIVERED, Status.DELIVERED],
        [Status.DELIVERED, Status.ACCEPTED],
    ]
    for case, statuses in enumerate(expected):
        events = provider.initial_events(UUID(int=case), submitted)
        assert [event.status for event in events] == statuses
        assert provider.initial_events(UUID(int=case), submitted) == events
    assert events[1].occurred_at < events[0].occurred_at
    assert TRANSITIONS[Status.DELIVERED] == set()
    assert Status.UNKNOWN not in TRANSITIONS[Status.ACCEPTED]
    assert Status.FAILED in TRANSITIONS[Status.UNKNOWN]
    template = active_template()
    assert template["rendered_text"].startswith("Здравствуйте, Анна!")
    assert "Ильфа" in template["rendered_text"]
    assert render(template, "  Мария   Ивановна ").startswith("Здравствуйте, Мария Ивановна!")
    assert render(template, " ").startswith("Здравствуйте!\n")
    assert "Анна" not in render(template, "Мария")
    with pytest.raises(ValueError, match="Invalid template slot"):
        render({"allowed_slots": ["clinic"], "text": "{clinic.upper}"})


@pytest.fixture
def integration(monkeypatch):
    url = os.getenv("MESSAGING_TEST_DATABASE_URL") or os.getenv("DATABASE_URL")
    if not url:
        pytest.skip("Set MESSAGING_TEST_DATABASE_URL for PostgreSQL integration")
    namespace = f"messaging_test_{uuid4().hex}"
    admin = create_async_engine(url, poolclass=NullPool)
    db = create_async_engine(
        url, poolclass=NullPool, connect_args={"server_settings": {"search_path": namespace}}
    )
    version = uuid4()
    snapshot = snapshot_schema(version)
    patients = [uuid4() for _ in range(7)]

    def migrate(connection, up):
        scripts = list(ScriptDirectory.from_config(Config("alembic.ini")).walk_revisions())
        with Operations.context(MigrationContext.configure(connection)):
            if up:
                for script in reversed(scripts):
                    script.module.upgrade()
            else:
                scripts[0].module.downgrade()

    async def prepare():
        async with admin.begin() as connection:
            await connection.execute(text(f"CREATE SCHEMA {namespace}"))
            await connection.execute(text(f"CREATE SCHEMA {snapshot}"))
        async with db.begin() as connection:
            await connection.run_sync(migrate, True)
            await connection.execute(
                text(f"""
                CREATE TABLE {snapshot}.mart_patient_features
                (patient_id uuid, frequency bigint, recency_days integer, last_visit_date date)
            """)
            )
            await connection.execute(
                text("""
                INSERT INTO analytics_snapshot_versions VALUES (:version)
            """),
                {"version": version},
            )
            await connection.execute(
                text("""
                INSERT INTO analytics_snapshot (version, as_of_date, source_captured_at, published_at)
                VALUES (:version, :today, now(), now())
            """),
                {"version": version, "today": TODAY},
            )
            for index, patient in enumerate(patients):
                old = TODAY - timedelta(days=200 if index != 5 else 10)
                await connection.execute(
                    text("""
                    INSERT INTO patients (id, source_system, matching_name, surname, given_name)
                    VALUES (:id, 'demo', :name, 'Демо', 'Пациент')
                """),
                    {"id": patient, "name": str(index)},
                )
                await add_visit(connection, patient, old, str(index))
                await connection.execute(
                    text(f"""
                    INSERT INTO {snapshot}.mart_patient_features VALUES (:id, :frequency, :recency, :date)
                """),
                    {
                        "id": patient,
                        "frequency": 2 if index == 6 else 1,
                        "recency": (TODAY - old).days,
                        "date": old,
                    },
                )

            await connection.execute(text(f"""
                CREATE TABLE {snapshot}.stg_visits AS
                SELECT id AS visit_id, patient_id, visit_date FROM visits
            """))
            await connection.execute(text(f"""
                CREATE TABLE {snapshot}.stg_visit_services AS
                SELECT visit_id, name AS service_name FROM visit_services
            """))

    async def test_connection():
        async with db.begin() as connection:
            yield connection

    async def cleanup():
        async with db.begin() as connection:
            await connection.run_sync(migrate, False)
        async with admin.begin() as connection:
            await connection.execute(text(f"DROP SCHEMA {namespace} CASCADE"))
            await connection.execute(text(f"DROP SCHEMA {snapshot} CASCADE"))
        await db.dispose()
        await admin.dispose()

    asyncio.run(prepare())
    monkeypatch.setitem(app.dependency_overrides, database, test_connection)
    monkeypatch.setenv("ILFA_PROXY_TOKEN", "a" * 32)
    monkeypatch.setenv("ILFA_PUBLIC_ORIGIN", "https://demo.test")
    monkeypatch.setenv("ILFA_DEMO_PROVIDER_TOKEN", PROVIDER_TOKEN)
    try:
        with TestClient(
            app,
            headers={
                "Authorization": "Bearer " + "a" * 32,
                "Origin": "https://demo.test",
                "X-Ilfa-Role": "operator",
                "X-Ilfa-User": "operator-demo",
            },
        ) as client:
            yield client, db, version, patients
    finally:
        asyncio.run(cleanup())


async def add_visit(connection, patient, visit_date, number):
    await connection.execute(
        text("""
        INSERT INTO visits (id, patient_id, source_system, visit_number_candidate, visit_date, revenue)
        VALUES (:id, :patient, 'demo', :number, :date, 0)
    """),
        {"id": uuid4(), "patient": patient, "number": number, "date": visit_date},
    )


def test_campaign_lifecycle(integration, monkeypatch):
    client, db, version, patients = integration

    def ok(response, expected=200):
        assert response.status_code == expected, response.text
        return response.json()

    created = ok(client.post("/api/v1/campaigns", json={"control_percent": 40}), 201)
    path = f"/api/v1/campaigns/{created['id']}"
    preview = ok(client.post(path + "/preview"))
    assert preview["version"] == str(version)
    assert preview["assignments"] == {"treatment": 3, "control": 2, "excluded": 2}
    assert preview["reason_counts"] == {
        "LAPSED_AFTER_FIRST_VISIT": 5,
        "FIRST_VISIT_TOO_RECENT": 1,
        "NOT_EXACTLY_ONE_VISIT": 1,
    }
    ok(client.patch(path, json={"expected_revision": created["revision"], "control_percent": 40, "window_days": 30}))
    stale = client.post(path + "/approve", json={"review_token": preview["review_token"]})
    assert stale.status_code == 409
    preview = ok(client.post(path + "/preview"))
    reviewed_texts = {row["patient_id"]: row["text"] for row in preview["examples"] if row["assignment"] == "treatment"}
    recipient_id, second_id, _ = reviewed_texts
    edited_text = "Здравствуйте! Спасибо, что были у нас на приёме."
    edits = {recipient_id: edited_text, second_id: edited_text}
    approval = {"review_token": preview["review_token"], "recipient_edits": edits}
    assert client.post(path + "/approve", json={
        **approval, "recipient_edits": {str(uuid4()): edited_text},
    }).status_code == 422
    assert client.post(path + "/approve", json={
        **approval, "recipient_edits": {recipient_id: " "},
    }).status_code == 422
    approved = ok(client.post(path + "/approve", json=approval))
    assert client.post(path + "/approve", json=approval).status_code == 200
    assert client.post(path + "/approve", json={
        **approval, "recipient_edits": {recipient_id: "Другая правка"},
    }).status_code == 409
    frozen = ok(client.post(path + "/preview"))
    reviewed_texts.update(edits)
    assert {row["patient_id"]: row["text"] for row in frozen["examples"] if row["assignment"] == "treatment"} == reviewed_texts
    assert approved["approved_by"] == "operator-demo" and approved["approved_at"]
    assert approved["template"] == preview["template"]
    assert len(reviewed_texts) == 3

    from app.messaging import service

    message_ids = [UUID(int=102), UUID(int=104), UUID(int=105)]
    allocated = iter(message_ids)
    monkeypatch.setattr(service, "uuid4", lambda: next(allocated))
    with ThreadPoolExecutor(max_workers=2) as pool:
        started, retried = pool.map(lambda _: ok(client.post(path + "/start")), range(2))
    assert retried == started
    assert started["started_at"] and started["window_start"]
    listed = ok(client.get(path + "/messages"))["items"]
    assert len(listed) == 3
    outdated_recipient = next(row for row in listed if row["id"] == str(UUID(int=105)))
    async def update_history():
        async with db.begin() as connection:
            await add_visit(connection, UUID(outdated_recipient["patient_id"]), TODAY - timedelta(days=1), "recent")

    asyncio.run(update_history())
    assert ok(client.post(path + "/preview")) == frozen

    submitted = {}
    submit = DemoProvider.submit

    async def capture_text(self, connection, message_id, text):
        submitted[message_id] = text
        return await submit(self, connection, message_id, text)

    monkeypatch.setattr(DemoProvider, "submit", capture_text)

    async def drain():
        async with db.connect() as connection:
            queued = (
                (
                    await connection.execute(
                        text("""
                SELECT id, payload FROM jobs WHERE type = 'message.send'
            """)
                    )
                )
                .mappings()
                .all()
            )
        assert len(queued) == 3
        interrupted = next(row for row in queued if row["payload"]["message_id"] == str(message_ids[0]))

        class InterruptedDemoProvider(DemoProvider):
            async def submit(self, connection, idempotency_key, body):
                recipient = next(row["patient_id"] for row in listed
                                 if row["id"] == str(idempotency_key))
                assert body == reviewed_texts[recipient]
                await super().submit(connection, idempotency_key, body)
                raise RuntimeError("interrupted after provider submission")

        with pytest.raises(RuntimeError, match="interrupted after provider submission"):
            async with db.begin() as connection:
                await service.send(connection, message_ids[0], InterruptedDemoProvider(), job_id=interrupted["id"])
        async with db.connect() as connection:
            assert await connection.scalar(text("SELECT count(*) FROM demo_submissions")) == 0

        handlers = messaging_handlers()
        redis_url = os.getenv("MESSAGING_TEST_REDIS_URL")
        if redis_url:
            stream = f"messaging-test:{uuid4()}"
            async with Redis.from_url(redis_url) as redis:
                try:
                    assert await OutboxPublisher(db, redis, stream=stream).publish() == 3
                    worker = Worker(JobStore(db), redis, handlers, consumer="first", stream=stream)
                    assert await worker.poll() == 3
                    async with db.connect() as connection:
                        assert (
                            await connection.scalar(
                                text("""
                            SELECT count(*) FROM jobs
                            WHERE type = 'message.send' AND status = 'succeeded'
                        """)
                            )
                            == 3
                        )
                    restarted = Worker(
                        JobStore(db), redis, handlers, consumer="second", stream=stream
                    )
                    for row in queued:
                        await redis.xadd(stream, {"job_id": str(row["id"]), "type": "message.send"})
                    assert await restarted.poll() == 3
                finally:
                    await redis.delete(stream)

        handler = handlers[JobType.MESSAGE_SEND]
        for row in queued:
            job = Job(row["id"], JobType.MESSAGE_SEND, row["payload"], 1, 5, uuid4())
            async with db.begin() as connection:
                await handler(connection, job)
                await handler(connection, job)

    asyncio.run(drain())
    statuses = {UUID(row["id"]).int: row for row in ok(client.get(path + "/messages"))["items"]}
    assert statuses[102]["status"] == "unknown"
    assert statuses[104]["status"] == "delivered"
    assert any(
        submitted[UUID(row["id"])] == edited_text
        for row in listed if row["patient_id"] in edits and row["id"] != str(UUID(int=105))
    )
    assert statuses[105]["skip_reason"] == "OCCASION_OUTDATED"
    assert ok(client.get(path))["status"] == "completed"

    events_path = f"/api/v1/messages/{UUID(int=104)}/events"
    events = ok(client.get(events_path))["items"]
    assert [event["status"] for event in events] == ["delivered", "accepted"]
    accepted = {**events[1], "message_id": str(UUID(int=104))}
    assert client.post("/api/v1/provider-events/demo", json=accepted).status_code == 401
    headers = {"Authorization": f"Bearer {PROVIDER_TOKEN}"}
    assert not ok(client.post("/api/v1/provider-events/demo", json=accepted, headers=headers))[
        "applied"
    ]
    late_accepted = {**accepted, "provider_event_id": str(uuid4())}
    assert ok(client.post("/api/v1/provider-events/demo", json=late_accepted, headers=headers))[
        "applied"
    ]
    report = ok(client.get(path + "/results"))
    assert report["delivered"] == 1 and report["accepted"] == 1
    assert report["message_status_counts"] == {"delivered": 1, "unknown": 1, "skipped": 1}
    assert report["treatment"]["assigned"] == 3
    assert report["control"]["assigned"] == 2
    assert report["treatment"]["returned_patients"] == 0

    confirm = f"/api/v1/messages/{UUID(int=102)}/demo-confirm"
    assert ok(client.post(confirm))["applied"]
    assert not ok(client.post(confirm))["applied"]

    async def late_import():
        start_date = date.fromisoformat(started["window_start"])
        async with db.begin() as connection:
            for index in range(2):
                await add_visit(
                    connection,
                    UUID(outdated_recipient["patient_id"]),
                    start_date + timedelta(days=index),
                    f"late-{index}",
                )
            await add_visit(
                connection, UUID(outdated_recipient["patient_id"]), start_date + timedelta(days=30), "at-end"
            )

    asyncio.run(late_import())
    updated = ok(client.get(path + "/results", params={"margin": "1250.50", "cost": "100"}))
    assert updated["is_demo"]
    assert updated["accepted"] == updated["delivered"] == updated["reach"] == 2
    assert updated["skipped_by_reason"] == {"OCCASION_OUTDATED": 1}
    assert updated["treatment"] == {
        "assigned": 3,
        "visits": 2,
        "returned_patients": 1,
        "return_rate_pct": "33.33",
    }
    assert updated["difference_pp"] == "33.33"
    assert updated["economics"]["scenario_net"] == "2401.00"
    ui = client.get(path + "/results/view")
    assert ui.status_code == 200
    assert "Результаты демо-кампании" in ui.text and "Сценарные допущения" in ui.text


def test_fresh_visit_and_cancel_prevent_demo_submission(integration):
    client, db, _, patients = integration

    def create_started_campaign():
        response = client.post("/api/v1/campaigns", json={})
        assert response.status_code == 201, response.text
        path = "/api/v1/campaigns/" + response.json()["id"]
        assert client.post(path + "/start").status_code == 409
        response = client.post(path + "/preview")
        assert response.status_code == 200, response.text
        review = response.json()
        assert client.post(path + "/approve", json={"review_token": review["review_token"]}).status_code == 200
        assert client.post(path + "/start").status_code == 200
        return path

    outdated = create_started_campaign()
    cancelled = create_started_campaign()
    assert client.post(cancelled + "/cancel").json()["status"] == "cancelled"

    async def drain():
        async with db.begin() as connection:
            for index, patient in enumerate(patients[:5]):
                await add_visit(connection, patient, TODAY, f"recent-{index}")
            queued = (
                (
                    await connection.execute(
                        text("""
                SELECT id, payload FROM jobs WHERE type = 'message.send'
            """)
                    )
                )
                .mappings()
                .all()
            )
            handler = messaging_handlers()[JobType.MESSAGE_SEND]
            for row in queued:
                await handler(
                    connection, Job(row["id"], JobType.MESSAGE_SEND, row["payload"], 1, 5, uuid4())
                )
            assert await connection.scalar(text("SELECT count(*) FROM demo_submissions")) == 0

    asyncio.run(drain())
    for path, reason in ((outdated, "OCCASION_OUTDATED"), (cancelled, "CAMPAIGN_INACTIVE")):
        report = client.get(path + "/results").json()
        assert report["metric_label"] == "Визиты после кампании"
        assert report["skipped_by_reason"] == {reason: 5}
        assert report["difference_pp"] is None


def test_invitation_review_sends_only_frozen_recipient_and_supports_retries(integration, monkeypatch):
    from app.messaging import invitations, service

    client, db, version, patients = integration
    queue = "/api/v1/invitation-reviews"
    action = f"{queue}/{patients[0]}/approve-and-send"

    def ok(response, status=200):
        assert response.status_code == status, response.text
        return response.json()

    def current():
        return next(
            row for row in ok(client.get(queue))["items"]
            if row["patient_id"] == str(patients[0])
        )

    def approve(token):
        return client.post(action, json={"review_token": token})

    viewer = {"X-Ilfa-Role": "viewer"}
    assert client.get(queue, headers=viewer).status_code == 403
    assert client.post(action, headers=viewer, json={"review_token": "a" * 64}).status_code == 403
    assert ok(client.get(queue, params={"limit": 1, "offset": 10})) == {
        "total": 5, "items": [], "limit": 1, "offset": 10,
    }

    first = current()
    token = first["review_token"]
    assert first["eligible_on"] == str(TODAY - timedelta(days=20))
    assert first["snapshot_version"] == str(version)
    assert first["draft"]["text"] and first["draft"]["blocks"]

    with monkeypatch.context() as patch:
        patch.setattr(invitations, "invitation", lambda _, **kwargs: None)
        assert current()["blocked_reason"] == "draft_missing"
        assert ok(approve(token), 409)["code"] == "invitation_draft_missing"

    with monkeypatch.context() as patch:
        patch.setattr(
            invitations, "invitation", lambda _, **kwargs: {**first["draft"], "text": "Обновлённый текст"},
        )
        assert ok(approve(token), 409)["code"] == "invitation_review_stale"

    from app.invitations.service import refresh_patient

    async def prepare_invitation(patient_id):
        async with db.begin() as connection:
            await refresh_patient(connection, patient_id, today=TODAY)

    asyncio.run(prepare_invitation(patients[0]))
    unified_queue = "/api/v1/invitations"
    [pending] = ok(client.get(unified_queue))["items"]
    assert pending["patient"]["id"] == str(patients[0])

    with ThreadPoolExecutor(max_workers=2) as pool:
        accepted, retry = pool.map(lambda _: ok(approve(token), 202), range(2))
    assert retry == accepted
    assert accepted["status"] == "queued" and accepted["is_demo"]
    assert ok(client.get(queue))["total"] == 4
    assert ok(client.get(unified_queue))["total"] == 0
    ok(client.post(f"{unified_queue}/{pending['id']}/approve", json={"revision": pending["revision"]}), 409)
    history = f"/api/v1/campaigns/{accepted['campaign_id']}/messages"
    [message] = ok(client.get(history))["items"]
    assert message["id"] == accepted["message_id"]
    assert message["patient_id"] == str(patients[0])
    assert message["status"] == "queued"

    class ReviewedTextProvider(DemoProvider):
        async def submit(self, connection, idempotency_key, body):
            assert body == first["draft"]["text"]
            return await super().submit(connection, idempotency_key, body)

    async def drain():
        async with db.begin() as connection:
            [(job_id,)] = (await connection.execute(
                text("SELECT j.id FROM jobs j JOIN job_outbox o ON o.job_id = j.id"),
            )).all()
            assert await connection.scalar(
                text("SELECT count(*) FROM staff_audit WHERE action = 'invitation.approve_and_send'"),
            ) == 1
            await service.send(
                connection, UUID(accepted["message_id"]), ReviewedTextProvider(), job_id=job_id,
            )

    asyncio.run(drain())
    [processed] = ok(client.get(history))["items"]
    assert processed["status"] in {"delivered", "unknown", "failed"}
    assert ok(approve(token), 202) == accepted

    unified_patient = patients[2]
    asyncio.run(prepare_invitation(unified_patient))
    legacy_review = next(row for row in ok(client.get(queue))["items"] if row["patient_id"] == str(unified_patient))
    [pending] = ok(client.get(unified_queue))["items"]
    assert pending["patient"]["id"] == str(unified_patient)
    ok(client.post(f"{unified_queue}/{pending['id']}/approve", json={"revision": pending["revision"]}), 202)
    assert all(row["patient_id"] != str(unified_patient) for row in ok(client.get(queue))["items"])
    response = client.post(
        f"{queue}/{unified_patient}/approve-and-send", json={"review_token": legacy_review["review_token"]},
    )
    assert ok(response, 409)["code"] == "invitation_review_stale"

    second_patient = patients[1]
    still_pending = ok(client.get(queue))["items"]
    next_review = next(row for row in still_pending if row["patient_id"] == str(second_patient))

    async def record_return():
        async with db.begin() as connection:
            await add_visit(connection, second_patient, TODAY, "return-between-review-and-approval")

    asyncio.run(record_return())
    response = client.post(
        f"{queue}/{second_patient}/approve-and-send",
        json={"review_token": next_review["review_token"]},
    )
    assert ok(response, 409)["code"] == "invitation_review_stale"
    assert all(row["patient_id"] != str(second_patient) for row in ok(client.get(queue))["items"])
