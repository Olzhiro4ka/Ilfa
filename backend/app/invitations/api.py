from datetime import date, datetime
from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field, StringConstraints
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection

from app.core.auth import Role, require_role
from app.messaging.api import Offset, PageSize, database, operator_identity
from app.messaging.invitations import LEGACY_APPROVED_VISITS

from . import service


def no_store(response: Response):
    response.headers["Cache-Control"] = "private, no-store"


router = APIRouter(
    prefix="/api/v1/invitations",
    tags=["invitations"],
    dependencies=[Depends(require_role(Role.operator)), Depends(no_store)],
)
Conn = Annotated[AsyncConnection, Depends(database, scope="function")]
InvitationStatus = Literal["pending", "approved", "queued", "accepted", "delivered", "failed", "unknown", "stopped"]


class InvitationReason(BaseModel):
    rule_id: str
    rule_version: int
    label: str
    source: str
    fact_date: date
    due_date: date


class InvitationBlock(BaseModel):
    id: str
    version: int


class InvitationPatient(BaseModel):
    id: UUID
    display_name: str


class InvitationHistoryEntry(BaseModel):
    status: InvitationStatus
    occurred_at: datetime
    reason: str | None


class Invitation(BaseModel):
    id: UUID
    revision: int
    status: InvitationStatus
    patient: InvitationPatient
    reason: InvitationReason
    alternatives: list[InvitationReason]
    consent: Literal["granted", "revoked", "missing"]
    booking_status: Literal["unknown", "no_match", "confirmed_match"]
    text: str
    blocks: list[InvitationBlock]
    channel: Literal["demo"]
    can_approve: bool
    stop_reason: str | None
    history: list[InvitationHistoryEntry]


class InvitationPage(BaseModel):
    items: list[Invitation]
    total: int
    limit: int
    offset: int


class InvitationApproval(BaseModel):
    revision: int = Field(ge=1)
    text: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=2000, pattern=r"^[^\x00]+$")] | None = None


def present(row, history):
    draft = row["draft"]
    return Invitation(
        **{key: draft[key] for key in (
            "patient", "reason", "alternatives", "consent", "booking_status", "text", "blocks", "channel",
        )},
        id=row["id"],
        revision=row["revision"],
        status=row["status"],
        stop_reason=row["stop_reason"],
        can_approve=row["status"] == "pending" and draft["can_approve"],
        history=history,
    )


@router.get("", response_model=InvitationPage)
async def invitations(
    connection: Conn, limit: PageSize = 50, offset: Offset = 0,
    status: Literal["active", "history"] = "active",
):
    rows = (await connection.execute(text(f"""
        WITH filtered AS (
            SELECT r.id, r.revision, r.draft, r.stop_reason, r.updated_at,
                CASE WHEN m.status = 'skipped' THEN 'stopped'
                    ELSE coalesce(m.status, r.status) END AS status
            FROM invitation_reviews r LEFT JOIN messages m ON m.invitation_id = r.id
            WHERE (r.status = 'pending') = :active
              AND (NOT :active OR NOT EXISTS (
                  SELECT 1 FROM ({LEGACY_APPROVED_VISITS}) legacy
                  WHERE legacy.patient_id = r.patient_id
                    AND legacy.occasion = r.draft->'occasion_keys'->>0
              ))
        ),
        counted AS (SELECT count(*) AS total FROM filtered)
        SELECT counted.total, page.* FROM counted
        LEFT JOIN LATERAL (
            SELECT * FROM filtered
            ORDER BY CASE WHEN :active THEN draft -> 'reason' ->> 'due_date' END, updated_at DESC, id
            LIMIT :limit OFFSET :offset
        ) AS page ON true ORDER BY CASE WHEN :active THEN page.draft -> 'reason' ->> 'due_date' END,
            page.updated_at DESC, page.id
    """), {"active": status == "active", "limit": limit, "offset": offset})).mappings().all()
    return InvitationPage(
        items=[present(row, []) for row in rows if row["id"] is not None],
        total=rows[0]["total"], limit=limit, offset=offset,
    )


async def load(connection: Conn, invitation_id: UUID) -> Invitation:
    row = (await connection.execute(text("""
        SELECT r.id, r.revision, r.draft, r.stop_reason,
            CASE WHEN m.status = 'skipped' THEN 'stopped'
                ELSE coalesce(m.status, r.status) END AS status,
            ARRAY(
                SELECT to_jsonb(history) FROM (
                    SELECT h.status, h.occurred_at, h.reason
                    FROM invitation_review_history h WHERE h.invitation_id = r.id
                    UNION ALL
                    SELECT e.status, e.occurred_at, NULL AS reason
                    FROM message_provider_events e WHERE e.message_id = m.id
                    ORDER BY occurred_at, status
                ) history
            ) AS history
        FROM invitation_reviews r LEFT JOIN messages m ON m.invitation_id = r.id
        WHERE r.id = :id
    """), {"id": invitation_id})).mappings().one_or_none()
    if row is None:
        raise HTTPException(404, "Приглашение не найдено")
    return present(row, row["history"])


@router.get("/{invitation_id}", response_model=Invitation)
async def invitation(invitation_id: UUID, connection: Conn):
    return await load(connection, invitation_id)


@router.post("/{invitation_id}/approve", response_model=Invitation, status_code=202)
async def approve(invitation_id: UUID, body: InvitationApproval, request: Request, connection: Conn):
    outcome = await service.approve(
        connection, invitation_id, body.revision, operator_identity(request), custom_text=body.text,
    )
    if outcome == "approved":
        return await load(connection, invitation_id)
    if outcome == "missing":
        raise HTTPException(404, "Приглашение не найдено")
    if outcome == "blocked":
        message = "Условия отправки временно не выполнены"
    else:
        message = "Приглашение изменилось. Проверьте текущую версию"
    # Persist any refreshed draft or stop event before the next request.
    return JSONResponse(
        {"code": "http_409", "message": message, "request_id": request.state.request_id},
        status_code=409,
        headers={"Cache-Control": "private, no-store"},
    )
