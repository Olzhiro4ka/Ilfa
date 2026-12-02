import json
from hashlib import sha256
from uuid import UUID, uuid4

from fastapi import HTTPException
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection

from app.analytics.refresh import snapshot_schema
from app.core.auth import production_enabled
from app.invitations.service import lock_patient, refresh_patient
from app.jobs import Job, JobType
from app.jobs.store import enqueue

from .blocks import INVITATION_TEMPLATE_VERSION, invitation
from .provider import TRANSITIONS, DemoProvider, Provider, ProviderEvent, Status
from .templates import active_template, render

MIN_RECENCY_DAYS = 180
SCENARIO = "lapsed-first-visit"
DEMO = {"provider": "demo", "is_demo": True}


async def rows(connection: AsyncConnection, sql: str, **params) -> list[dict]:
    result = await connection.execute(text(sql), params)
    return [dict(row) for row in result.mappings()]


async def campaign(connection: AsyncConnection, campaign_id: UUID, *, lock=False) -> dict:
    clause = " FOR UPDATE" if lock else ""
    records = await rows(
        connection, "SELECT * FROM campaigns WHERE id = :id" + clause, id=campaign_id
    )
    if not records:
        raise HTTPException(404, "Кампания не найдена")
    return records[0]


def delivery():
    return {"provider": "unconfigured", "is_demo": False} if production_enabled() else DEMO


def describe(record: dict) -> dict:
    return {**record, **delivery(), "scenario": SCENARIO}


async def candidates(connection: AsyncConnection, record: dict) -> tuple[dict, list[dict]]:
    snapshots = await rows(connection, "SELECT version, as_of_date FROM analytics_snapshot")
    if not snapshots:
        raise HTTPException(409, "Срез аналитики ещё не опубликован")
    snapshot = snapshots[0]
    schema = snapshot_schema(snapshot["version"])
    audience = await rows(
        connection,
        f"""
        SELECT f.patient_id, p.given_name,
               CASE
                   WHEN f.frequency <> 1 THEN 'NOT_EXACTLY_ONE_VISIT'
                   WHEN f.recency_days < :days THEN 'FIRST_VISIT_TOO_RECENT'
                   WHEN :production AND NOT (
                       SELECT count(*) = 1 AND coalesce(max(v.visit_date) = f.last_visit_date, false)
                       FROM visits v WHERE v.patient_id = f.patient_id
                   ) THEN 'NOT_EXACTLY_ONE_VISIT'
                   ELSE 'LAPSED_AFTER_FIRST_VISIT'
               END AS reason_code
        FROM {schema}.mart_patient_features f
        JOIN patients p ON p.id = f.patient_id
        ORDER BY f.patient_id
    """,
        days=MIN_RECENCY_DAYS, production=production_enabled(),
    )
    qualified = sorted(
        (row for row in audience if row["reason_code"] == "LAPSED_AFTER_FIRST_VISIT"),
        key=lambda row: sha256(record["id"].bytes + row["patient_id"].bytes).digest(),
    )
    percent = record["control_percent"]
    control_size = 0
    if percent and len(qualified) >= 2:
        control_size = min(len(qualified) - 1, max(1, (len(qualified) * percent + 50) // 100))
    control = {row["patient_id"] for row in qualified[:control_size]}
    for row in audience:
        if row["reason_code"] != "LAPSED_AFTER_FIRST_VISIT":
            row["assignment"] = "excluded"
        else:
            row["assignment"] = "control" if row["patient_id"] in control else "treatment"
    return snapshot, audience


def invitation_template(audience=()):
    selected = invitation()
    recipients = {}
    for row in audience:
        if row["assignment"] != "treatment":
            continue
        recipients[str(row["patient_id"])] = invitation(row["given_name"], key=row["patient_id"])
    return freeze_invitation_template(selected, recipients)


def freeze_invitation_template(selected: dict, recipients: dict) -> dict:
    return {
        "recipient_drafts": recipients,
        "id": "lapsed-first-visit-blocks", "version": INVITATION_TEMPLATE_VERSION, "allowed_slots": [],
        "text": selected["text"], "rendered_text": selected["text"],
        "blocks": selected["blocks"], "reason": selected["reason"],
    }


def review_token(record: dict, snapshot: dict, template: dict, audience: list[dict]) -> str:
    content = json.dumps([record["revision"], snapshot, template, audience], default=str, sort_keys=True)
    return sha256(content.encode()).hexdigest()


async def approve(
    connection: AsyncConnection, record: dict, actor: str, expected_review: str | None = None,
    recipient_edits: dict[UUID, str] | None = None,
) -> dict:
    if record["approved_at"] is not None:
        drafts = (record["template"] or {}).get("recipient_drafts", {})
        if recipient_edits and any(
            drafts.get(str(patient_id), {}).get("text") != message
            for patient_id, message in recipient_edits.items()
        ):
            raise HTTPException(409, "Кампания уже утверждена с другими текстами")
        return record
    if record["status"] != "draft":
        raise HTTPException(409, "Кампания недоступна для утверждения")
    snapshot, audience = await candidates(connection, record)
    template = invitation_template(audience) if expected_review is not None else active_template(record["id"])
    if expected_review is not None and review_token(record, snapshot, template, audience) != expected_review:
        raise HTTPException(409, "Состав аудитории или настройки изменились. Повторите проверку")
    if recipient_edits:
        drafts = template.get("recipient_drafts", {})
        for patient_id, message in recipient_edits.items():
            draft = drafts.get(str(patient_id))
            if draft is None:
                raise HTTPException(422, "Получатель правки не входит в рассылку")
            draft["text"] = message
    return await approve_frozen(connection, record, actor, snapshot, audience, template)


async def approve_frozen(
    connection: AsyncConnection, record: dict, actor: str, snapshot: dict, audience: list[dict],
    template: dict,
) -> dict:
    if audience:
        await connection.execute(
            text("""
            INSERT INTO campaign_audience (campaign_id, patient_id, assignment, reason_code)
            VALUES (:campaign_id, :patient_id, :assignment, :reason_code)
        """),
            [{**row, "campaign_id": record["id"]} for row in audience],
        )
    result = await rows(
        connection,
        """
        UPDATE campaigns SET status = 'approved', snapshot_version = :version,
            as_of_date = :as_of_date, template = CAST(:template AS jsonb),
            approved_by = :actor, approved_at = clock_timestamp()
        WHERE id = :id RETURNING *
    """,
        **snapshot,
        template=json.dumps(template),
        actor=actor,
        id=record["id"],
    )
    return result[0]


async def complete_if_drained(connection: AsyncConnection, campaign_id: UUID) -> None:
    await connection.execute(
        text("""
        UPDATE campaigns SET status = 'completed'
        WHERE id = :id AND status = 'running'
          AND NOT EXISTS (
              SELECT 1 FROM messages WHERE campaign_id = :id AND status = 'queued'
          )
    """),
        {"id": campaign_id},
    )


async def start(connection: AsyncConnection, record: dict) -> dict:
    campaign_id = record["id"]
    if record["started_at"] is not None:
        return record
    if record["status"] != "approved":
        raise HTTPException(409, "Сначала утвердите кампанию")
    await connection.execute(
        text("""
        UPDATE campaigns SET status = 'running', started_at = statement_timestamp(),
            window_start = (statement_timestamp() AT TIME ZONE 'Europe/Moscow')::date
        WHERE id = :id
    """),
        {"id": campaign_id},
    )
    recipients = await rows(
        connection,
        """
        SELECT patient_id FROM campaign_audience
        WHERE campaign_id = :id AND assignment = 'treatment'
    """,
        id=campaign_id,
    )
    for recipient in recipients:
        message_id = uuid4()
        job_id = await enqueue(connection, JobType.MESSAGE_SEND, {"message_id": str(message_id)})
        await connection.execute(
            text("""
            INSERT INTO messages (id, campaign_id, patient_id, job_id)
            VALUES (:id, :campaign_id, :patient_id, :job_id)
        """),
            {"id": message_id, "campaign_id": campaign_id, "job_id": job_id, **recipient},
        )
    await complete_if_drained(connection, campaign_id)
    return await campaign(connection, campaign_id)


async def record_event(connection: AsyncConnection, event: ProviderEvent) -> bool:
    if event.status not in {Status.ACCEPTED, Status.DELIVERED, Status.FAILED, Status.UNKNOWN}:
        raise HTTPException(422, "Недопустимый статус события")
    patient_id = await connection.scalar(text("""
        SELECT m.patient_id FROM messages m JOIN demo_submissions s ON s.message_id = m.id
        WHERE m.id = :id
    """), {"id": event.message_id})
    if patient_id is None:
        raise HTTPException(404, "Демо-отправка не найдена")
    await lock_patient(connection, patient_id)
    message = await connection.scalar(
        text("SELECT status FROM messages WHERE id = :id FOR UPDATE"),
        {"id": event.message_id},
    )
    inserted = await connection.scalar(
        text("""
        INSERT INTO message_provider_events (provider_event_id, message_id, status, occurred_at)
        VALUES (:provider_event_id, :message_id, :status, :occurred_at)
        ON CONFLICT (provider_event_id) DO NOTHING
        RETURNING provider_event_id
    """),
        event.model_dump(),
    )
    if inserted is None:
        return False
    if event.status in TRANSITIONS[Status(message)]:
        await connection.execute(
            text("""
            UPDATE messages SET status = :status WHERE id = :id
        """),
            {"status": event.status, "id": event.message_id},
        )
    if event.status == Status.ACCEPTED:
        await refresh_patient(connection, patient_id)
    return True


async def send(
    connection: AsyncConnection, message_id: UUID, provider: Provider, *, job_id: UUID
) -> None:
    origin = (await connection.execute(text("""
        SELECT campaign_id, invitation_id, patient_id FROM messages WHERE id = :id AND job_id = :job_id
    """), {"id": message_id, "job_id": job_id})).one_or_none()
    if origin is None:
        return
    if origin.invitation_id is not None:
        from app.invitations.service import send as send_invitation

        await send_invitation(connection, message_id, provider, job_id=job_id)
        return
    campaign_id = origin.campaign_id
    record = await campaign(connection, campaign_id, lock=True)
    patient_record = await lock_patient(connection, origin.patient_id)
    message = (
        await rows(
            connection,
            """
        SELECT * FROM messages WHERE id = :id FOR UPDATE
    """,
            id=message_id,
        )
    )[0]
    if message["status"] != Status.QUEUED:
        return

    reason = None
    patient = {"patient_id": message["patient_id"]}
    given_name = patient_record["given_name"]
    current = await connection.scalar(
        text("""
        SELECT count(*) = 1 AND max(visit_date) <=
            (statement_timestamp() AT TIME ZONE 'Europe/Moscow')::date - CAST(:days AS integer)
        FROM visits WHERE patient_id = :patient_id
    """),
        {**patient, "days": MIN_RECENCY_DAYS},
    )
    if record["status"] != "running":
        reason = "CAMPAIGN_INACTIVE"
    elif not current:
        reason = "OCCASION_OUTDATED"

    if reason:
        await connection.execute(
            text("""
            UPDATE messages SET status = 'skipped', skip_reason = :reason WHERE id = :id
        """),
            {"id": message_id, "reason": reason},
        )
    else:
        template = record["template"]
        if "recipient_drafts" in template:
            message_text = template["recipient_drafts"][str(message["patient_id"])]["text"]
        else:
            message_text = render(template, given_name or "") if "greeting" in template[
                "allowed_slots"
            ] else template["rendered_text"]
        for event in await provider.submit(connection, message_id, message_text):
            await record_event(connection, event)
    await complete_if_drained(connection, campaign_id)


def messaging_handlers():
    provider: Provider = DemoProvider()

    async def handle(connection: AsyncConnection, job: Job) -> None:
        if production_enabled():
            return
        await send(connection, UUID(job.payload["message_id"]), provider, job_id=job.id)

    return {JobType.MESSAGE_SEND: handle}
