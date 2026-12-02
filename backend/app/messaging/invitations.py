"""Operator review of a single A05 invitation backed by the campaign outbox."""

import json
from hashlib import sha256
from uuid import UUID

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection

from app.analytics.refresh import snapshot_schema
from app.core.audit import record_action
from app.core.auth import production_enabled
from app.invitations.service import refresh_patient

from . import service
from .blocks import OCCASION, invitation

CAMPAIGN_ID_SQL = "md5('ilfa:invitation-review:' || v.id::text)::uuid"
LEGACY_APPROVED_VISITS = f"""
    SELECT v.patient_id, 'general:' || v.id || ':' || v.visit_date AS occasion
    FROM visits v JOIN campaigns legacy ON legacy.id = {CAMPAIGN_ID_SQL}
    WHERE legacy.approved_at IS NOT NULL AND legacy.template ? 'invitation_review_token'
"""
ERROR_MESSAGES = {
    "invitation_review_stale": "Задача или текст изменились. Откройте актуальную версию.",
    "invitation_consent_required": "Для отправки нужно действующее согласие пациента.",
    "invitation_draft_missing": "Для этого приглашения нет подходящего черновика.",
}


class InvitationConflict(Exception):
    def __init__(self, code: str):
        super().__init__(ERROR_MESSAGES[code])
        self.code = code


async def published(connection: AsyncConnection, *, lock: bool = False) -> dict | None:
    clause = " FOR SHARE" if lock else ""
    records = await service.rows(
        connection, "SELECT version, as_of_date FROM analytics_snapshot" + clause
    )
    return records[0] if records else None


def eligible_query(snapshot: dict) -> str:
    schema = snapshot_schema(snapshot["version"])
    return f"""
        SELECT f.patient_id, p.given_name, concat_ws(' ', p.surname, p.given_name) AS patient_name,
               v.id AS visit_id, v.visit_date AS last_visit_date,
               v.visit_date + CAST(:days AS integer) AS eligible_on,
               {CAMPAIGN_ID_SQL} AS campaign_id,
               coalesce(c.granted, false) AS consent_granted,
               c.updated_at AS consent_updated_at
        FROM {schema}.mart_patient_features f
        JOIN patients p ON p.id = f.patient_id
        JOIN visits v ON v.patient_id = f.patient_id AND v.visit_date = f.last_visit_date
        LEFT JOIN messaging_consents c ON c.patient_id = f.patient_id
        WHERE f.frequency = 1 AND f.recency_days >= :days
          AND v.visit_date <= (statement_timestamp() AT TIME ZONE 'Europe/Moscow')::date
                              - CAST(:days AS integer)
          AND NOT EXISTS (
              SELECT 1 FROM visits other
              WHERE other.patient_id = f.patient_id AND other.id <> v.id
          )
          AND NOT EXISTS (
              SELECT 1 FROM invitation_reviews r
              WHERE r.patient_id = v.patient_id AND r.approved_by IS NOT NULL
                AND r.draft->'occasion_keys'->>0 = 'general:' || v.id || ':' || v.visit_date
          )
    """


def review_item(snapshot: dict, recipient: dict) -> dict:
    granted = recipient["consent_granted"]
    configured = invitation(recipient["given_name"], key=recipient["patient_id"]) if granted else None
    draft = {**configured, "template_version": service.INVITATION_TEMPLATE_VERSION} if configured else None
    item = {
        "patient_id": recipient["patient_id"],
        "patient_name": recipient["patient_name"],
        "last_visit_date": recipient["last_visit_date"],
        "eligible_on": recipient["eligible_on"],
        "as_of_date": snapshot["as_of_date"],
        "snapshot_version": snapshot["version"],
        "reason_code": OCCASION,
        "consent_granted": granted,
        "draft": draft,
        "blocked_reason": (
            "consent_required" if not granted else ("draft_missing" if draft is None else None)
        ),
        "review_token": None,
    }
    if draft is not None:
        payload = [recipient["visit_id"], recipient["consent_updated_at"], item]
        serialized = json.dumps(payload, default=str, sort_keys=True)
        item["review_token"] = sha256(serialized.encode()).hexdigest()
    return item


async def queue(connection: AsyncConnection, limit: int, offset: int) -> dict:
    page = {"items": [], "total": 0, "limit": limit, "offset": offset}
    snapshot = await published(connection)
    if snapshot is None:
        return page

    result = await service.rows(
        connection,
        f"""
        WITH candidates AS (
            {eligible_query(snapshot)}
        ), pending AS (
            SELECT candidates.* FROM candidates
            LEFT JOIN campaigns ON campaigns.id = candidates.campaign_id
            WHERE campaigns.id IS NULL
        )
        SELECT total.n AS total, page.*
        FROM (SELECT count(*) AS n FROM pending) total
        LEFT JOIN LATERAL (
            SELECT * FROM pending
            ORDER BY consent_granted DESC, last_visit_date, patient_id
            LIMIT :limit OFFSET :offset
        ) AS page ON true
        ORDER BY page.consent_granted DESC, page.last_visit_date, page.patient_id
        """,
        days=service.MIN_RECENCY_DAYS, limit=limit, offset=offset,
    )
    return {
        **page, "total": result[0]["total"],
        "items": [review_item(snapshot, row) for row in result if row["patient_id"] is not None],
    }


async def queued_result(
    connection: AsyncConnection, patient_id: UUID, review_token: str
) -> dict | None:
    result = await service.rows(
        connection,
        f"""
        SELECT m.campaign_id, m.id AS message_id
        FROM visits v
        JOIN campaigns c ON c.id = {CAMPAIGN_ID_SQL}
        JOIN messages m ON m.campaign_id = c.id AND m.patient_id = v.patient_id
        WHERE v.patient_id = :patient_id AND c.template->>'invitation_review_token' = :token
        """,
        patient_id=patient_id, token=review_token,
    )
    return {**service.DEMO, **result[0], "status": "queued"} if result else None


async def approve_and_send(
    connection: AsyncConnection, patient_id: UUID, review_token: str, actor: str
) -> dict:
    # Ingestion and consent changes obtain this same patient lock.
    patient = await connection.scalar(
        text("SELECT id FROM patients WHERE id = :id FOR UPDATE"), {"id": patient_id}
    )
    if patient is None:
        raise InvitationConflict("invitation_review_stale")

    queued = await queued_result(connection, patient_id, review_token)
    if queued is not None:
        return queued

    if production_enabled():
        existing = await service.rows(connection, f"""
            SELECT c.id FROM visits v JOIN campaigns c ON c.id = {CAMPAIGN_ID_SQL}
            WHERE v.patient_id = :patient AND c.template->>'invitation_review_token' = :token
              AND c.approved_at IS NOT NULL AND c.created_by = :actor
        """, patient=patient_id, token=review_token, actor=actor)
        if existing:
            return {"campaign_id": existing[0]["id"], "status": "channel_unconfigured", "is_demo": False}

    snapshot = await published(connection, lock=True)
    recipients = (
        await service.rows(
            connection,
            eligible_query(snapshot) + " AND f.patient_id = :patient_id",
            patient_id=patient_id, days=service.MIN_RECENCY_DAYS,
        )
        if snapshot is not None else []
    )
    if not recipients:
        raise InvitationConflict("invitation_review_stale")

    recipient = recipients[0]
    item = review_item(snapshot, recipient)
    if item["blocked_reason"] is not None:
        raise InvitationConflict(f"invitation_{item['blocked_reason']}")
    if item["review_token"] != review_token:
        raise InvitationConflict("invitation_review_stale")

    campaign_id = recipient["campaign_id"]
    records = await service.rows(
        connection,
        """
        INSERT INTO campaigns (id, control_percent, window_days, created_by)
        VALUES (:id, 0, 30, :actor) ON CONFLICT (id) DO NOTHING RETURNING *
        """,
        id=campaign_id, actor=actor,
    )
    if not records:
        raise InvitationConflict("invitation_review_stale")

    template = service.freeze_invitation_template(item["draft"], {str(patient_id): item["draft"]})
    template["invitation_review_token"] = review_token
    audience = [{"patient_id": patient_id, "assignment": "treatment", "reason_code": OCCASION}]
    approved = await service.approve_frozen(connection, records[0], actor, snapshot, audience, template)
    await refresh_patient(connection, patient_id)
    if production_enabled():
        await record_action(connection, actor, "invitation.create", campaign_id)
        await record_action(connection, actor, "invitation.approve", campaign_id)
        return {"campaign_id": campaign_id, "status": "channel_unconfigured", "is_demo": False}
    await service.start(connection, approved)
    await record_action(connection, actor, "invitation.approve_and_send", campaign_id)
    return await queued_result(connection, patient_id, review_token)
