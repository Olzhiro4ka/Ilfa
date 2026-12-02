import hashlib
import json
from dataclasses import replace
from datetime import date
from uuid import UUID, uuid4

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection

from app.analytics.refresh import snapshot_schema
from app.core.audit import record_action
from app.core.auth import demo_enabled, production_enabled
from app.jobs import JobType, enqueue
from app.messaging.provider import Provider

from . import rules


# Inclusions are verified against committed visit history. Patient row locking
# serializes normalization, review, and submission.
async def lock_patient(connection: AsyncConnection, patient_id: UUID):
    return (await connection.execute(text("""
        SELECT id, surname, given_name FROM patients WHERE id = :id FOR UPDATE
    """), {"id": patient_id})).mappings().one_or_none()


async def review_date(connection: AsyncConnection) -> date:
    return await connection.scalar(text(
        "SELECT (statement_timestamp() AT TIME ZONE 'Europe/Moscow')::date"
    ))


async def published_cutoff(connection):
    return (await connection.execute(text(
        "SELECT version, as_of_date FROM analytics_snapshot"
    ))).one_or_none()


async def facts_for(connection: AsyncConnection, patient_id: UUID, today: date,
                    *, ignore_message_id: UUID | None = None, version: UUID | None = None):
    from app.messaging.invitations import LEGACY_APPROVED_VISITS

    schema = snapshot_schema(version) if version else None
    visits = f"{schema}.stg_visits" if schema else "visits"
    services = f"{schema}.stg_visit_services" if schema else "visit_services"
    visit_id = "visit_id" if schema else "id"
    service_name = "service_name" if schema else "name"
    params = {
        "id": patient_id, "today": today, "hygiene": rules.DEMO_HYGIENE_SERVICE,
        "ignore": ignore_message_id,
    }
    row = (await connection.execute(text(f"""
        SELECT
            recent.id AS visit_id, recent.visit_date,
            hygiene.id AS hygiene_id, hygiene.visit_date AS hygiene_date,
            (
                SELECT max((e.occurred_at AT TIME ZONE 'Europe/Moscow')::date)
                FROM message_provider_events e JOIN messages m ON m.id = e.message_id
                WHERE m.patient_id = :id AND e.status = 'accepted'
                  AND m.id IS DISTINCT FROM CAST(:ignore AS uuid)
            ) AS last_accepted,
            ARRAY(
                SELECT r.draft -> 'occasion_keys' ->> 0
                FROM invitation_reviews r JOIN messages m ON r.id = m.invitation_id
                JOIN demo_submissions s ON s.message_id = m.id
                WHERE r.patient_id = :id AND m.id IS DISTINCT FROM CAST(:ignore AS uuid)
                UNION ALL
                SELECT legacy.occasion FROM ({LEGACY_APPROVED_VISITS}) legacy
                WHERE legacy.patient_id = :id
            ) AS consumed
        FROM patients p
        LEFT JOIN LATERAL (
            SELECT {visit_id} AS id, visit_date FROM {visits}
            WHERE patient_id = p.id AND visit_date <= :today
            ORDER BY visit_date DESC, {visit_id} LIMIT 1
        ) recent ON true
        LEFT JOIN LATERAL (
            SELECT v.{visit_id} AS id, v.visit_date FROM {visits} v
            WHERE v.patient_id = p.id AND v.visit_date <= :today AND EXISTS (
                SELECT FROM {services} s WHERE s.visit_id = v.{visit_id} AND s.{service_name} = :hygiene
            )
            ORDER BY v.visit_date DESC, v.{visit_id} LIMIT 1
        ) hygiene ON true
        WHERE p.id = :id
    """), params)).mappings().one()
    plans = {}
    booked = set()
    booking_known = False
    if demo_enabled():
        plan_rows = await connection.execute(text("""
            SELECT kind, due_date FROM invitation_demo_plans WHERE patient_id = :id AND active
        """), params)
        plans = {kind: due for kind, due in plan_rows}
        bookings = await connection.execute(text("""
            SELECT DISTINCT kind FROM invitation_demo_bookings
            WHERE patient_id = :id AND confirmed AND booking_date >= :today
        """), params)
        booked = set(bookings.scalars())
        if booked:
            booked.add("general")
        booking_known = bool(await connection.scalar(text("""
            SELECT EXISTS (SELECT FROM invitation_demo_booking_coverage WHERE patient_id = :id)
        """), params))

    return rules.Facts(
        today=today,
        last_visit=(str(row["visit_id"]), row["visit_date"]) if row["visit_id"] else None,
        last_hygiene=(str(row["hygiene_id"]), row["hygiene_date"]) if row["hygiene_id"] else None,
        plans=plans,
        booked_kinds=frozenset(booked),
        booking_known=booking_known,
        last_accepted=row["last_accepted"],
        consumed=frozenset(row["consumed"]),
    )


async def current_facts(connection, patient_id, today=None, *, ignore_message_id=None):
    cutoff = await published_cutoff(connection) if today is None else None
    if cutoff is None:
        return await facts_for(
            connection, patient_id, today or await review_date(connection), ignore_message_id=ignore_message_id,
        )
    facts = await facts_for(
        connection, patient_id, cutoff.as_of_date, version=cutoff.version, ignore_message_id=ignore_message_id,
    )
    live = await facts_for(
        connection, patient_id, await review_date(connection),
        ignore_message_id=ignore_message_id,
    )
    return replace(
        live,
        today=cutoff.as_of_date,
        last_visit=facts.last_visit if facts.last_visit == live.last_visit else None,
        last_hygiene=facts.last_hygiene if facts.last_hygiene == live.last_hygiene else None,
    )


def snapshot(patient, candidates: list[rules.Candidate], facts: rules.Facts,
             blocked: str | None) -> dict:
    return {
        "patient": {
            "id": str(patient["id"]),
            "display_name": " ".join(filter(None, (patient["surname"], patient["given_name"]))),
        },
        "reason": candidates[0].public(),
        "alternatives": [candidate.public() for candidate in candidates[1:]],
        "booking_status": "no_match" if facts.booking_known else "unknown",
        "can_approve": blocked is None,
        "occasion_keys": [candidate.key for candidate in candidates],
        **rules.render(
            candidates[0].kind, patient["given_name"], planned=candidates[0].kind in facts.plans,
            past_plan=candidates[0].due_date < facts.today,
            key=patient["id"],
        ),
    }


def canonical(draft: dict) -> tuple[str, str]:
    encoded = json.dumps(draft, sort_keys=True, ensure_ascii=False)
    return encoded, hashlib.sha256(encoded.encode()).hexdigest()


async def add_history(connection, invitation_id, status, reason=None):
    await connection.execute(text("""
        INSERT INTO invitation_review_history (invitation_id, status, reason)
        VALUES (:id, :status, :reason)
    """), {"id": invitation_id, "status": status, "reason": reason})


async def stop_review(connection, record, reason):
    changes = {}
    if reason == rules.BOOKING_MATCH:
        changes["booking_status"] = "confirmed_match"
    await connection.execute(text("""
        UPDATE invitation_reviews SET status = 'stopped', stop_reason = :reason,
            draft = CASE WHEN status = 'pending' THEN draft || CAST(:changes AS jsonb) ELSE draft END,
            updated_at = clock_timestamp()
        WHERE id = :id
    """), {"id": record["id"], "reason": reason, "changes": json.dumps(changes)})
    await add_history(connection, record["id"], "stopped", reason)


async def refresh_patient(connection: AsyncConnection, patient_id: UUID, *,
                          today: date | None = None) -> None:
    patient = await lock_patient(connection, patient_id)
    if patient is None:
        return
    await refresh_locked(connection, patient, today)


async def refresh_locked(connection, patient, today=None):
    patient_id = patient["id"]
    pending = (await connection.execute(text("""
        SELECT * FROM invitation_reviews WHERE patient_id = :patient_id AND status = 'pending'
    """), {"patient_id": patient_id})).mappings().one_or_none()
    if today is None and pending is None and await published_cutoff(connection) is None:
        return
    queued = await connection.scalar(text("""
        SELECT EXISTS (
            SELECT FROM messages WHERE patient_id = :id
            AND invitation_id IS NOT NULL AND status = 'queued'
        )
    """), {"id": patient_id})
    if queued:
        return
    facts = await current_facts(connection, patient_id, today)
    candidates, blocked = rules.choose(facts)
    if not candidates:
        if pending:
            await stop_review(connection, pending, blocked)
        return
    draft, fingerprint = canonical(snapshot(patient, candidates, facts, blocked))
    if pending and pending["fingerprint"] == fingerprint:
        return
    if production_enabled() and await connection.scalar(text("""
        SELECT EXISTS (SELECT 1 FROM invitation_reviews
          WHERE patient_id = :id AND status = 'approved'
            AND draft->'occasion_keys'->>0 = :occasion)
    """), {"id": patient_id, "occasion": candidates[0].key}):
        if pending:
            await stop_review(connection, pending, rules.CHANGED)
        return
    invitation_id = pending["id"] if pending else uuid4()
    await connection.execute(text("""
        INSERT INTO invitation_reviews (id, patient_id, status, draft, fingerprint, stop_reason)
        VALUES (:id, :patient_id, 'pending', CAST(:draft AS jsonb), :fingerprint, :blocked)
        ON CONFLICT (id) DO UPDATE SET draft = excluded.draft, fingerprint = excluded.fingerprint,
            revision = invitation_reviews.revision + 1, stop_reason = excluded.stop_reason,
            updated_at = clock_timestamp()
    """), {
        "id": invitation_id, "patient_id": patient_id, "draft": draft,
        "fingerprint": fingerprint, "blocked": blocked,
    })
    await add_history(connection, invitation_id, "pending", blocked or (rules.CHANGED if pending else None))
    if pending is None and production_enabled():
        await record_action(connection, "system", "invitation.create", invitation_id)


async def refresh_reviews(connection, today=None):
    patients = (await connection.execute(text("""
        SELECT patient_id FROM visits
        UNION
        SELECT patient_id FROM invitation_demo_plans WHERE :demo
        UNION
        SELECT patient_id FROM invitation_reviews WHERE status = 'pending'
        ORDER BY patient_id
    """), {"demo": demo_enabled()})).scalars().all()
    for patient_id in patients:
        await refresh_patient(connection, patient_id, today=today)
    return len(patients)


async def refresh_calendar(connection: AsyncConnection, *, today: date | None = None) -> int:
    today = today or await review_date(connection)
    checkpoint = await connection.scalar(text("SELECT review_date FROM invitation_calendar"))
    if checkpoint is not None and checkpoint >= today:
        return 0
    acquired = await connection.scalar(text("""
        INSERT INTO invitation_calendar (review_date) VALUES (:today)
        ON CONFLICT (singleton) DO UPDATE SET review_date = excluded.review_date
        WHERE invitation_calendar.review_date < excluded.review_date
        RETURNING review_date
    """), {"today": today})
    if not acquired:
        return 0
    return await refresh_reviews(connection, today)


async def reconcile_failed(connection: AsyncConnection) -> None:
    failed = (await connection.execute(text("""
        SELECT r.id, r.patient_id, m.id AS message_id
        FROM invitation_reviews r JOIN messages m ON m.invitation_id = r.id
        JOIN jobs j ON j.id = m.job_id
        WHERE m.status = 'queued' AND j.status = 'failed'
        ORDER BY r.patient_id
    """))).mappings()
    for record in failed:
        await lock_patient(connection, record["patient_id"])
        await stop_send(connection, record, record["message_id"], rules.QUEUE_FAILED)


async def stop_send(connection, record, message_id, reason):
    changed = await connection.scalar(text("""
        UPDATE messages SET status = 'skipped', skip_reason = :reason
        WHERE id = :id AND status = 'queued' RETURNING id
    """), {"id": message_id, "reason": reason})
    if changed:
        await stop_review(connection, record, reason)


async def approve(connection: AsyncConnection, invitation_id: UUID, revision: int, actor: str,
                  *, custom_text: str | None = None):
    patient_id = await connection.scalar(text("""
        SELECT patient_id FROM invitation_reviews WHERE id = :id
    """), {"id": invitation_id})
    if patient_id is None:
        return "missing"
    patient = await lock_patient(connection, patient_id)
    await refresh_locked(connection, patient)
    record = (await connection.execute(text("""
        SELECT * FROM invitation_reviews WHERE id = :id
    """), {"id": invitation_id})).mappings().one()
    if record["approved_by"] == actor and record["revision"] == revision:
        return "approved" if custom_text in (None, record["draft"]["text"]) else "conflict"
    if record["status"] != "pending" or record["revision"] != revision:
        return "conflict"
    if record["stop_reason"] is not None:
        return "blocked"
    if custom_text is not None:
        # The fingerprint tracks the occasion and remains valid for worker revalidation.
        await connection.execute(text("""
            UPDATE invitation_reviews
            SET draft = jsonb_set(draft, '{text}', to_jsonb(CAST(:message AS text)))
            WHERE id = :id
        """), {"id": invitation_id, "message": custom_text})
    if production_enabled():
        await connection.execute(text("""
            UPDATE invitation_reviews SET status = 'approved', approved_by = :actor,
                updated_at = clock_timestamp() WHERE id = :id
        """), {"id": invitation_id, "actor": actor})
        await add_history(connection, invitation_id, "approved", "channel_unconfigured")
        await record_action(connection, actor, "invitation.approve", invitation_id)
        return "approved"
    message_id = uuid4()
    job_id = await enqueue(connection, JobType.MESSAGE_SEND, {"message_id": str(message_id)})
    await connection.execute(text("""
        INSERT INTO messages (id, invitation_id, patient_id, job_id)
        VALUES (:message, :invitation, :patient, :job)
    """), {"message": message_id, "invitation": invitation_id, "patient": patient_id, "job": job_id})
    await connection.execute(text("""
        UPDATE invitation_reviews SET status = 'queued', approved_by = :actor,
            updated_at = clock_timestamp()
        WHERE id = :id
    """), {"id": invitation_id, "actor": actor})
    await add_history(connection, invitation_id, "queued")
    await record_action(connection, actor, "invitation.approve", invitation_id)
    return "approved"


async def send(connection: AsyncConnection, message_id: UUID, provider: Provider, *, job_id: UUID):
    from app.messaging.service import record_event

    record = (await connection.execute(text("""
        SELECT r.* FROM invitation_reviews r JOIN messages m ON r.id = m.invitation_id
        WHERE m.id = :id AND m.job_id = :job
    """), {"id": message_id, "job": job_id})).mappings().one_or_none()
    if record is None:
        return
    patient = await lock_patient(connection, record["patient_id"])
    state = await connection.scalar(text("""
        SELECT status FROM messages WHERE id = :id FOR UPDATE
    """), {"id": message_id})
    if state != "queued" or record["status"] != "queued":
        return
    facts = await current_facts(connection, patient["id"], ignore_message_id=message_id)
    candidates, blocked = rules.choose(facts)
    if not blocked:
        draft = snapshot(patient, candidates, facts, None)
        _, fingerprint = canonical(draft)
        if fingerprint != record["fingerprint"] and not matches_legacy_draft(draft, record):
            blocked = rules.CHANGED
    if blocked:
        await stop_send(connection, record, message_id, blocked)
    else:
        for event in await provider.submit(connection, message_id, record["draft"]["text"]):
            await record_event(connection, event)
    await refresh_locked(connection, patient)


def matches_legacy_draft(draft: dict, record) -> bool:
    # Queued invitations keep the fingerprint recorded before the API fields were removed.
    stored = record["draft"]
    if "consent" not in stored or "consent_version" not in stored:
        return False
    _, fingerprint = canonical(draft | {
        "consent": stored["consent"],
        "consent_version": stored["consent_version"],
    })
    return fingerprint == record["fingerprint"]
