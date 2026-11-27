import os
from collections import Counter
from collections.abc import AsyncIterator
from datetime import UTC, date, datetime
from decimal import Decimal
from html import escape
from secrets import compare_digest
from typing import Annotated, Any, Literal
from uuid import UUID, uuid4

from fastapi import APIRouter, Depends, Header, HTTPException, Query, Request, Response
from fastapi.responses import HTMLResponse
from pydantic import AwareDatetime, BaseModel, Field
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection

from app.core.audit import record_action
from app.core.auth import Role, demo_enabled, production_enabled, require_role
from app.core.contracts import Page
from app.db.database import engine
from app.invitations.service import refresh_patient

from . import invitations, service
from .provider import DemoProvider, ProviderEvent, Status
from .results import results

router = APIRouter(prefix="/api/v1", tags=["messaging"])
viewer = Depends(require_role(Role.viewer))
operator = Depends(require_role(Role.operator))


class CampaignCreate(BaseModel):
    control_percent: int = Field(0, ge=0, le=99)
    window_days: int = Field(30, ge=1, le=365)


class DraftCreate(CampaignCreate):
    creation_key: UUID | None = None


class DraftUpdate(CampaignCreate):
    expected_revision: int = Field(ge=1)


class ApproveRequest(BaseModel):
    review_token: str = Field(min_length=64, max_length=64)


class TemplateView(BaseModel):
    id: str
    version: int
    allowed_slots: list[str]
    text: str
    rendered_text: str
    blocks: list[str] | None = None
    reason: str | None = None


class CampaignView(CampaignCreate):
    id: UUID
    status: str
    revision: int = 1
    updated_at: datetime | None = None
    updated_by: str | None = None
    created_by: str | None = None
    created_at: datetime
    snapshot_version: UUID | None
    as_of_date: date | None
    template: TemplateView | None
    approved_at: datetime | None
    approved_by: str | None
    started_at: datetime | None
    window_start: date | None
    scenario: str
    provider: str
    is_demo: bool


class ConsentChange(BaseModel):
    granted: bool
    expected_updated_at: AwareDatetime | None = None


class DemoView(BaseModel):
    provider: str
    is_demo: bool


class AudienceExample(BaseModel):
    blocks: list[str] | None = None
    patient_id: UUID
    assignment: Literal["treatment", "control", "excluded"]
    reason_code: str
    text: str | None


class DemoTest(DemoView):
    status: Status
    template: TemplateView


class Preview(DemoView):
    review_token: str | None = None
    version: UUID
    as_of_date: date
    template: TemplateView
    assignments: dict[str, int]
    reason_counts: dict[str, int]
    examples: list[AudienceExample]


class MessageView(BaseModel):
    id: UUID
    patient_id: UUID
    status: Status
    skip_reason: str | None


class EventView(BaseModel):
    provider_event_id: UUID
    status: Status
    occurred_at: datetime
    received_at: datetime


class MessageHistory(DemoView):
    items: list[MessageView]
    total: int | None = None


class EventHistory(DemoView):
    items: list[EventView]


class InvitationDraft(BaseModel):
    text: str
    blocks: list[str]
    reason: str
    template_version: int


class InvitationReview(BaseModel):
    patient_id: UUID
    patient_name: str
    last_visit_date: date
    eligible_on: date
    as_of_date: date
    snapshot_version: UUID
    reason_code: Literal["LAPSED_AFTER_FIRST_VISIT"]
    consent_granted: bool
    draft: InvitationDraft | None
    blocked_reason: Literal["consent_required", "draft_missing"] | None
    review_token: str | None


class InvitationQueued(BaseModel):
    campaign_id: UUID
    message_id: UUID
    status: Literal["queued"]
    provider: Literal["demo"]
    is_demo: Literal[True]


class InvitationApproved(BaseModel):
    campaign_id: UUID
    status: Literal["channel_unconfigured"]
    is_demo: Literal[False]


class ConsentView(DemoView):
    granted: bool


class CallbackResult(DemoView):
    applied: bool


class GroupResult(BaseModel):
    assigned: int
    visits: int
    returned_patients: int
    return_rate_pct: Decimal | None


class Economics(BaseModel):
    label: str
    basis: str
    margin_per_visit: str
    cost: str
    scenario_net: str


class CampaignResults(DemoView):
    campaign_id: UUID
    status: str
    window_start: date | None
    window_end_exclusive: date | None
    metric_label: str
    control_enabled: bool
    treatment: GroupResult
    control: GroupResult
    difference_pp: Decimal | None
    reach: int
    accepted: int
    delivered: int
    message_status_counts: dict[str, int]
    excluded_by_reason: dict[str, int]
    skipped_by_reason: dict[str, int]
    economics: Economics


async def database() -> AsyncIterator[AsyncConnection]:
    db = engine()
    try:
        async with db.begin() as connection:
            yield connection
    finally:
        await db.dispose()


Conn = Annotated[AsyncConnection, Depends(database)]
Money = Annotated[Decimal, Query(ge=0, max_digits=14, decimal_places=2)]
PageSize = Annotated[int, Query(ge=1, le=200)]
Offset = Annotated[int, Query(ge=0)]


def operator_identity(request: Request) -> str:
    actor = (request.state.actor or "").strip()
    if not actor or len(actor) > 128:
        raise HTTPException(403, "Прокси не передал идентификатор сотрудника")
    return actor


def authorize_provider(authorization: Annotated[str, Header()] = "") -> None:
    if production_enabled():
        raise HTTPException(404, "Демо-провайдер отключён")
    secret = os.environ.get("ILFA_DEMO_PROVIDER_TOKEN", "")
    if len(secret) < 32 or not compare_digest(authorization.encode(), f"Bearer {secret}".encode()):
        raise HTTPException(401, "Недопустимый токен демо-провайдера")


@router.get(
    "/invitation-reviews", dependencies=[operator], response_model=Page[InvitationReview],
)
async def invitation_reviews(
    connection: Conn, response: Response, limit: PageSize = 25, offset: Offset = 0,
):
    response.headers["Cache-Control"] = "no-store"
    return await invitations.queue(connection, limit, offset)


@router.post(
    "/invitation-reviews/{patient_id}/approve-and-send",
    dependencies=[operator],
    response_model=Annotated[InvitationQueued | InvitationApproved, Field(discriminator="status")],
    status_code=202,
)
async def approve_invitation(patient_id: UUID, body: ApproveRequest, request: Request, connection: Conn):
    return await invitations.approve_and_send(
        connection, patient_id, body.review_token, operator_identity(request),
    )


@router.post("/campaigns", dependencies=[operator], response_model=CampaignView, status_code=201)
async def create_campaign(body: DraftCreate, request: Request, connection: Conn):
    actor = operator_identity(request)
    records = await service.rows(
        connection,
        """
        INSERT INTO campaigns (id, control_percent, window_days, created_by, creation_key)
        VALUES (:id, :control_percent, :window_days, :actor, :creation_key)
        ON CONFLICT (creation_key) DO NOTHING
        RETURNING *
        """,
        id=uuid4(), actor=actor, **body.model_dump(),
    )
    if records:
        await record_action(connection, actor, "campaign.create", records[0]["id"])
    else:
        records = await service.rows(
            connection, "SELECT * FROM campaigns WHERE creation_key = :key",
            key=body.creation_key,
        )
        record = records[0]
        if record["created_by"] != actor:
            raise HTTPException(409, "Ключ создания уже использован")
    return service.describe(records[0])


@router.patch("/campaigns/{campaign_id}", dependencies=[operator], response_model=CampaignView)
async def update_draft(campaign_id: UUID, body: DraftUpdate, request: Request, connection: Conn):
    actor = operator_identity(request)
    record = await service.campaign(connection, campaign_id, lock=True)
    if record["status"] != "draft" or record["revision"] != body.expected_revision:
        raise HTTPException(409, "Черновик изменился. Проверьте актуальную версию")
    updated = await service.rows(connection, """
        UPDATE campaigns SET window_days = :days, control_percent = :control,
            revision = revision + 1, updated_by = :actor, updated_at = clock_timestamp()
        WHERE id = :id RETURNING *
    """, days=body.window_days, control=body.control_percent, actor=actor, id=campaign_id)
    await record_action(connection, actor, "campaign.update", campaign_id)
    return service.describe(updated[0])


@router.post("/campaigns/{campaign_id}/demo-test", dependencies=[operator], response_model=DemoTest)
async def demo_test(campaign_id: UUID, connection: Conn):
    if production_enabled():
        raise HTTPException(404, "Демо-провайдер отключён")
    record = await service.campaign(connection, campaign_id)
    template = record["template"] or service.invitation_template()
    # A fixed synthetic key drives the provider's acceptance path. No patient is addressed.
    events = DemoProvider().initial_events(UUID(int=5), datetime.now(UTC))
    return {**service.delivery(), "status": events[0].status, "template": template}


@router.get("/campaigns", dependencies=[viewer], response_model=list[CampaignView])
async def list_campaigns(connection: Conn, limit: PageSize = 50, offset: Offset = 0):
    return [
        service.describe(row)
        for row in await service.rows(
            connection,
            """
        SELECT * FROM campaigns ORDER BY created_at DESC, id LIMIT :limit OFFSET :offset
    """,
            limit=limit,
            offset=offset,
        )
    ]


@router.get("/campaigns/{campaign_id}", dependencies=[viewer], response_model=CampaignView)
async def get_campaign(campaign_id: UUID, connection: Conn):
    return service.describe(await service.campaign(connection, campaign_id))


@router.post("/campaigns/{campaign_id}/preview", dependencies=[operator], response_model=Preview)
async def preview(campaign_id: UUID, connection: Conn, response: Response):
    response.headers["Cache-Control"] = "no-store"
    record = await service.campaign(connection, campaign_id, lock=True)
    if record["approved_at"] is None:
        snapshot, audience = await service.candidates(connection, record)
        template = service.invitation_template(audience)
    else:
        snapshot = {"version": record["snapshot_version"], "as_of_date": record["as_of_date"]}
        audience = await service.rows(
            connection,
            """
            SELECT patient_id, assignment, reason_code FROM campaign_audience
            WHERE campaign_id = :id ORDER BY patient_id
        """,
            id=campaign_id,
        )
        template = record["template"]
    examples = []
    recipient_drafts = template.get("recipient_drafts")
    for row in audience:
        assignment = row["assignment"]
        if assignment != "treatment" or recipient_drafts is None:
            if any(example["assignment"] == assignment for example in examples):
                continue
        selected = (recipient_drafts or {}).get(str(row["patient_id"]))
        examples.append({
            **row,
            "text": selected["text"] if selected else (
                template["rendered_text"] if assignment == "treatment" else None
            ),
            "blocks": selected["blocks"] if selected else None,
        })
    return {
        **service.delivery(),
        **snapshot,
        "template": template,
        "examples": examples,
        "review_token": service.review_token(record, snapshot, template, audience)
        if record["status"] == "draft" else None,
        "reason_counts": Counter(row["reason_code"] for row in audience),
        "assignments": Counter(row["assignment"] for row in audience),
    }


@router.post(
    "/campaigns/{campaign_id}/approve", dependencies=[operator], response_model=CampaignView
)
async def approve(campaign_id: UUID, request: Request, connection: Conn, body: ApproveRequest | None = None):
    actor = operator_identity(request)
    record = await service.campaign(connection, campaign_id, lock=True)
    if body is None and (production_enabled() or demo_enabled()) and record["approved_at"] is None:
        raise HTTPException(422, "Сначала проверьте состав аудитории и шаблон")
    approved = await service.approve(connection, record, actor, body.review_token if body else None)
    if record["approved_at"] is None:
        await record_action(connection, actor, "campaign.approve", campaign_id)
    return service.describe(approved)


@router.post("/campaigns/{campaign_id}/start", dependencies=[operator], response_model=CampaignView)
async def start(campaign_id: UUID, request: Request, connection: Conn):
    if production_enabled():
        raise HTTPException(409, "Канал доставки не настроен")
    record = await service.campaign(connection, campaign_id, lock=True)
    if record["started_at"] is not None:
        return service.describe(record)
    started = await service.start(connection, record)
    await record_action(connection, operator_identity(request), "campaign.start", campaign_id)
    return service.describe(started)


@router.post(
    "/campaigns/{campaign_id}/cancel", dependencies=[operator], response_model=CampaignView
)
async def cancel(campaign_id: UUID, request: Request, connection: Conn):
    record = await service.campaign(connection, campaign_id, lock=True)
    if record["status"] == "cancelled":
        return service.describe(record)
    if record["status"] == "completed":
        raise HTTPException(409, "Кампания завершена")
    record = (
        await service.rows(
            connection,
            """
        UPDATE campaigns SET status = 'cancelled' WHERE id = :id RETURNING *
    """,
            id=campaign_id,
        )
    )[0]
    await record_action(connection, operator_identity(request), "campaign.cancel", campaign_id)
    return service.describe(record)


@router.put(
    "/patients/{patient_id}/messaging-consent", dependencies=[operator], response_model=ConsentView
)
async def set_consent(patient_id: UUID, body: ConsentChange, request: Request, connection: Conn):
    actor = operator_identity(request)
    patient = await connection.scalar(
        text("""
        SELECT id FROM patients WHERE id = :id FOR UPDATE
    """),
        {"id": patient_id},
    )
    if patient is None:
        raise HTTPException(404, "Пациент не найден")
    previous = await connection.execute(
        text("SELECT granted, updated_at FROM messaging_consents WHERE patient_id = :id"), {"id": patient_id},
    )
    current = previous.mappings().one_or_none()
    if current is not None and current["granted"] == body.granted:
        return {**service.delivery(), "granted": body.granted}
    updated_at = current["updated_at"] if current is not None else None
    if "expected_updated_at" in body.model_fields_set and updated_at != body.expected_updated_at:
        raise HTTPException(409, "Согласие изменилось. Проверьте текущую запись")
    await connection.execute(
        text("""
        INSERT INTO messaging_consents (patient_id, granted, updated_by)
        VALUES (:id, :granted, :actor)
        ON CONFLICT (patient_id) DO UPDATE
        SET granted = EXCLUDED.granted, updated_by = EXCLUDED.updated_by, updated_at = clock_timestamp()
    """),
        {"id": patient_id, "granted": body.granted, "actor": actor},
    )
    await record_action(connection, actor, "consent.grant" if body.granted else "consent.revoke", patient_id)
    await refresh_patient(connection, patient_id)
    return {**service.delivery(), "granted": body.granted}


@router.get(
    "/campaigns/{campaign_id}/messages", dependencies=[operator], response_model=MessageHistory
)
async def messages(
    campaign_id: UUID, connection: Conn, limit: PageSize = 50, offset: Offset = 0,
    status: Status | None = None,
):
    await service.campaign(connection, campaign_id)
    criteria = "campaign_id = :id" + (" AND status = :status" if status else "")
    parameters = {"id": campaign_id, "status": status}
    records = await service.rows(
        connection,
        f"""
        SELECT id, patient_id, status, skip_reason FROM messages WHERE {criteria}
        ORDER BY id LIMIT :limit OFFSET :offset
        """,
        **parameters, limit=limit, offset=offset,
    )
    total = await connection.scalar(text(f"SELECT count(*) FROM messages WHERE {criteria}"), parameters)
    return {**service.delivery(), "items": records, "total": total}


@router.get("/messages/{message_id}/events", dependencies=[operator], response_model=EventHistory)
async def events(message_id: UUID, connection: Conn, limit: PageSize = 50, offset: Offset = 0):
    if not await connection.scalar(
        text("SELECT id FROM messages WHERE id = :id"), {"id": message_id}
    ):
        raise HTTPException(404, "Сообщение не найдено")
    items = await service.rows(
        connection,
        """
        SELECT provider_event_id, status, occurred_at, received_at FROM message_provider_events
        WHERE message_id = :id ORDER BY received_at, provider_event_id LIMIT :limit OFFSET :offset
    """,
        id=message_id,
        limit=limit,
        offset=offset,
    )
    return {**service.delivery(), "items": items}


@router.post(
    "/provider-events/demo",
    dependencies=[Depends(authorize_provider)],
    response_model=CallbackResult,
)
async def callback(event: ProviderEvent, connection: Conn):
    return {**service.delivery(), "applied": await service.record_event(connection, event)}


@router.post(
    "/messages/{message_id}/demo-confirm", dependencies=[operator], response_model=CallbackResult
)
async def confirm(message_id: UUID, connection: Conn):
    if production_enabled():
        raise HTTPException(404, "Демо-провайдер отключён")
    submitted = await connection.scalar(
        text("""
        SELECT submitted_at FROM demo_submissions WHERE message_id = :id
    """),
        {"id": message_id},
    )
    if submitted is None or message_id.int % 5 != 2:
        raise HTTPException(404, "Демо-таймаут не найден")
    applied = False
    for event in DemoProvider().confirmation(message_id, submitted):
        applied |= await service.record_event(connection, event)
    return {**service.delivery(), "applied": applied}


@router.get(
    "/campaigns/{campaign_id}/results", dependencies=[viewer], response_model=CampaignResults
)
async def campaign_results(
    campaign_id: UUID, connection: Conn, margin: Money = Decimal(0), cost: Money = Decimal(0)
):
    return await results(connection, campaign_id, margin, cost)


@router.get(
    "/campaigns/{campaign_id}/results/view", dependencies=[viewer], response_class=HTMLResponse
)
async def results_view(
    campaign_id: UUID, connection: Conn, margin: Money = Decimal(0), cost: Money = Decimal(0)
):
    data = await results(connection, campaign_id, margin, cost)

    def show(value: Any) -> str:
        return "—" if value is None else escape(str(value))

    group_rows = "".join(
        f"<tr><th scope='row'>{label}</th>"
        + "".join(f"<td>{show(value)}</td>" for value in data[group].values())
        + "</tr>"
        for group, label in (("treatment", "Отправка"), ("control", "Контроль"))
        if group == "treatment" or data["control_enabled"]
    )
    skip_labels = {
        "CONSENT_REVOKED": "Согласие отозвано",
        "CAMPAIGN_INACTIVE": "Кампания остановлена",
        "OCCASION_OUTDATED": "Повод утратил актуальность",
    }
    skipped = (
        "".join(
            f"<li>{show(skip_labels[reason])} — {count}</li>"
            for reason, count in data["skipped_by_reason"].items()
        )
        or "<li>Нет пропусков</li>"
    )
    unknown = data["message_status_counts"].get("unknown", 0)
    failed = data["message_status_counts"].get("failed", 0)
    return f"""<!doctype html>
<html lang="ru"><meta charset="utf-8"><meta name="viewport" content="width=device-width">
<title>Результаты демо-кампании</title>
<style>
body{{font:1rem system-ui;color:#192522;background:#f4f7f5;margin:2rem auto;padding:0 1rem;max-width:60rem}}
table{{border-collapse:collapse;width:100%;background:white}}th,td{{padding:.6rem;text-align:left}}
tr{{border-bottom:1px solid #cbd8d0}} form{{display:flex;gap:1rem;flex-wrap:wrap;align-items:end}}
label{{display:grid;gap:.25rem}}input,button{{font:inherit;padding:.4rem;max-width:14rem}}
</style>
<main><h1>Результаты демо-кампании</h1>
<p>Окно наблюдения по Москве: {show(data["window_start"])} — {show(data["window_end_exclusive"])}
 (конец не включён)</p>
<p>Охват: {data["reach"]}. Принято провайдером: {data["accepted"]}.
 Доставлено: {data["delivered"]}. Неизвестный результат: {unknown}. Ошибки: {failed}.</p>
<h2>Пропуски отправки</h2><ul>{skipped}</ul>
<h2>{show(data["metric_label"])}</h2>
<div style="overflow:auto"><table><thead><tr><th>Группа</th><th>Назначено</th><th>Визиты</th>
<th>Вернувшиеся пациенты</th><th>Доля, %</th></tr></thead><tbody>{group_rows}</tbody></table></div>
{f"<p>Разница, п. п.: {show(data['difference_pp'])}</p>" if data["control_enabled"] else ""}
<h2>Сценарные допущения</h2>
<form><label>Маржинальный доход на визит
<input name="margin" type="number" min="0" step="0.01" value="{show(margin)}"></label>
<label>Затраты <input name="cost" type="number" min="0" step="0.01" value="{show(cost)}"></label>
<button type="submit">Пересчитать</button></form>
<p>Сценарный результат по наблюдаемым визитам группы отправки:
 {show(data["economics"]["scenario_net"])}</p></main></html>"""
