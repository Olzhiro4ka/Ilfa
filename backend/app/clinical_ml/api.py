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
from app.messaging.blocks import invitation
from app.messaging.service import MIN_RECENCY_DAYS

router = APIRouter(prefix="/api/v1", dependencies=[Depends(require_role(Role.operator))])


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


def draft_for(patient):
    if patient["granted"] is not True:
        return None, "Требуется действующее согласие на связь."
    if patient["frequency"] != 1 or patient["recency_days"] < MIN_RECENCY_DAYS:
        return None, "В опубликованном срезе повод для приглашения не подтверждён."
    if not patient["occasion_current"]:
        return None, "Текущая история визитов больше не соответствует поводу приглашения."
    selected = invitation(patient.get("given_name") or "")
    if selected is None:
        return None, "Нет подходящей комбинации. Требуется ручная проверка."
    return MessageDraft(template_id="lapsed-first-visit-blocks", version=1, **selected), None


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
        SELECT p.given_name, f.frequency, f.recency_days, c.granted,
               (SELECT count(*) = 1 AND max(visit_date) <=
                   (statement_timestamp() AT TIME ZONE 'Europe/Moscow')::date - CAST(:days AS integer)
                FROM visits WHERE patient_id = f.patient_id) AS occasion_current
        FROM {schema}.mart_patient_features f
        JOIN patients p ON p.id = f.patient_id
        LEFT JOIN messaging_consents c ON c.patient_id = f.patient_id
        WHERE f.patient_id = :patient
        """,
        patient=patient_id,
        days=MIN_RECENCY_DAYS,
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
    draft, reason = draft_for(people[0])
    return PatientTools(prediction=prediction, draft=draft, draft_reason=reason)
