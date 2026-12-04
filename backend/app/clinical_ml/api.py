import os
from datetime import date
from functools import lru_cache
from pathlib import Path
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Response
from pydantic import BaseModel
from starlette.concurrency import run_in_threadpool

from app.analytics.api import Connection, published_snapshot, rows
from app.analytics.refresh import snapshot_schema
from app.core.auth import Role, production_enabled, require_role
from app.invitations import rules
from app.invitations.service import current_facts
from app.messaging.blocks import INVITATION_TEMPLATE_VERSION, SIGNATURE, Block, greeting, invitation

router = APIRouter(prefix="/api/v1", dependencies=[Depends(require_role(Role.operator))])
REPEAT_VISIT = Block(
    "repeat-visit-follow-up",
    "Вы уже бывали у нас, и с последнего приёма прошло какое-то время. Хотите запланировать следующий визит или пока в этом нет нужды?",
    4,
    (
        "Будем рады снова вас увидеть. Давно с вами не виделись. Если вы собирались к нам снова, какой день для вас был бы удобным?",
        "Спасибо, что доверяете нам заботу о вашем здоровье. Мы давно с вами не виделись. Как у вас дела? Если хочется что-то обсудить до следующего визита, можно написать здесь.",
    ),
)


class ReturnPrediction(BaseModel):
    probability: float
    algorithm: str
    version: str
    trained_at: str
    as_of_date: date


class MessageDraft(BaseModel):
    template_id: str
    version: int
    text: str
    blocks: list[str]
    reason: str


class PatientTools(BaseModel):
    prediction: ReturnPrediction | None
    draft: MessageDraft | None
    draft_reason: str | None


@lru_cache(maxsize=1)
def load_model(path, signature):
    import joblib

    return joblib.load(path)


def predict(history, cutoff, location=None):
    if location is None and not production_enabled():
        location = os.environ.get("ILFA_VISIT_MODEL")
    if not location or not history:
        return None
    path = Path(location)
    try:
        stat = path.stat()
    except FileNotFoundError:
        return None
    from app.clinical_ml.model_store import probability as score

    artifact = load_model(path, (stat.st_ino, stat.st_mtime_ns, stat.st_size))
    probability = score(artifact, history, cutoff)
    if probability is None:
        return None
    metadata = artifact["metadata"]
    return ReturnPrediction(
        probability=round(float(probability), 6),
        algorithm=metadata.get("algorithm", "logistic"),
        version=metadata["version"],
        trained_at=metadata["trained_at"],
        as_of_date=cutoff,
    )


def draft_for(patient, facts: rules.Facts):
    candidate = next(
        (item for item in rules.due_candidates(facts) if item.kind not in facts.booked_kinds),
        None,
    )
    name = patient["given_name"] or ""
    if candidate and candidate.kind == "general":
        if patient["frequency"] == 1:
            selected = invitation(name, key=patient.get("id"))
            selected["reason"] = "Повторный визит после первого приёма"
            return MessageDraft(
                template_id="lapsed-first-visit-blocks", version=INVITATION_TEMPLATE_VERSION, **selected,
            ), None
        body = REPEAT_VISIT.select(patient.get("id"))
        greeting_block, salutation = greeting(name)
        return MessageDraft(
            template_id=REPEAT_VISIT.id, version=REPEAT_VISIT.version,
            text="\n\n".join((salutation, body.text, SIGNATURE.text)),
            blocks=[block.reference for block in (greeting_block, body, SIGNATURE)],
            reason="Следующий визит после длительного перерыва",
        ), None
    if candidate is None and facts.last_visit is None:
        return None, "Обновите срез, чтобы подготовить текст по актуальной истории визитов."
    kind = candidate.kind if candidate else "general"
    rule = rules.RULES[kind]
    rendered = rules.render(kind, name, key=patient.get("id"), planned=kind in facts.plans, past_plan=candidate is not None and candidate.due_date < facts.today)
    return MessageDraft(
        template_id=rule.id, version=rule.version, text=rendered["text"],
        blocks=[f"{block['id']}@{block['version']}" for block in rendered["blocks"]],
        reason=rule.label if candidate else "Уточнить, остались ли вопросы после визита",
    ), None


@router.get("/patients/{patient_id}/clinical-tools")
async def patient_tools(
    patient_id: UUID, connection: Connection, response: Response
) -> PatientTools:
    response.headers["Cache-Control"] = "no-store"
    snapshot = await published_snapshot(connection)
    if snapshot is None:
        raise HTTPException(404, "Срез аналитики ещё не опубликован")
    schema = snapshot_schema(snapshot.version)
    people = await rows(
        connection,
        f"""
        SELECT p.id, p.given_name, f.frequency
        FROM {schema}.mart_patient_features f
        JOIN patients p ON p.id = f.patient_id
        WHERE f.patient_id = :patient
        """,
        patient=patient_id,
    )
    if not people:
        raise HTTPException(404, "Пациент отсутствует в опубликованном срезе")
    history = []
    location = None
    if production_enabled():
        from .model_store import managed_file, managed_root
        from .registry import active_version

        version = await active_version(connection)
        if version:
            try:
                location = managed_file(managed_root(), version, "model.joblib")
            except FileNotFoundError:
                pass
    if location or (not production_enabled() and os.environ.get("ILFA_VISIT_MODEL")):
        visits = await rows(
            connection,
            f"""
            SELECT v.visit_date,
                   CASE WHEN EXISTS (SELECT 1 FROM {schema}.stg_visit_services s
                                     WHERE s.visit_id = v.visit_id)
                        THEN v.revenue::text END AS revenue
            FROM {schema}.stg_visits v
            WHERE patient_id = :patient AND visit_date <= :cutoff
            ORDER BY visit_date, visit_id
            """,
            patient=patient_id,
            cutoff=snapshot.as_of_date,
        )
        history = [[item["visit_date"].isoformat(), item["revenue"]] for item in visits]
    prediction = await run_in_threadpool(predict, history, snapshot.as_of_date, location)
    facts = await current_facts(connection, patient_id)
    draft, reason = draft_for(people[0], facts)
    return PatientTools(prediction=prediction, draft=draft, draft_reason=reason)
