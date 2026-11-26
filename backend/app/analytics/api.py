from datetime import date, datetime
from enum import StrEnum
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, BeforeValidator
from sqlalchemy import text

from app.core.auth import Role, require_role
from app.core.contracts import Money, Page, VisitSummary
from app.db.database import engine

from .refresh import snapshot_schema

router = APIRouter(prefix="/api/v1", dependencies=[Depends(require_role(Role.viewer))])
Amount = Annotated[Money, BeforeValidator(lambda value: format(value, ".2f"))]
Limit = Annotated[int, Query(ge=1, le=100)]
Offset = Annotated[int, Query(ge=0)]


class SegmentId(StrEnum):
    NEW = "new"
    REPEAT_HIGH_REVENUE = "repeat_high_revenue"
    ONE_TIME = "one_time"
    LONG_ABSENT = "long_absent"


class Snapshot(BaseModel):
    version: UUID
    as_of_date: date
    source_captured_at: datetime
    published_at: datetime


class Published(BaseModel):
    snapshot: Snapshot | None


class Membership(BaseModel):
    segment_id: SegmentId
    reason_code: str


class SegmentCount(Membership):
    patient_count: int


class Segments(Published, Page[SegmentCount]):
    pass


class Patient(BaseModel):
    patient_id: UUID
    surname: str
    given_name: str
    first_visit_date: date
    last_visit_date: date
    recency_days: int
    frequency: int
    monetary: Amount
    possible_unfinished_stage: bool | None
    memberships: list[Membership]


class Patients(Published, Page[Patient]):
    pass


class PatientDetail(Published, Patient):
    messaging_consent: bool | None = None
    consent_updated_at: datetime | None = None
    visits: Page[VisitSummary]


class Daily(BaseModel):
    visit_date: date
    visit_count: int
    patient_count: int
    revenue: Amount


class Monthly(BaseModel):
    month: date
    visit_count: int
    revenue: Amount


class ServiceRevenue(BaseModel):
    service_name: str
    line_count: int
    quantity: str
    revenue: Amount


class Cohort(BaseModel):
    cohort_month: date
    as_of_date: date
    horizon_days: int
    cohort_size: int
    revenue: Amount
    revenue_per_patient: Amount


class Overview(Published):
    visit_count: int
    patient_count: int
    revenue: Amount
    visits_daily: list[Daily]
    visits_monthly: list[Monthly]
    service_revenue: list[ServiceRevenue]
    ltv_cohorts: list[Cohort]


async def connect():
    database = engine()
    try:
        async with database.connect() as connection:
            yield connection
    finally:
        await database.dispose()


Connection = Annotated[object, Depends(connect)]


async def published_snapshot(connection) -> Snapshot | None:
    row = (
        (
            await connection.execute(
                text("""
            SELECT version, as_of_date, source_captured_at, published_at
            FROM analytics_snapshot
        """)
            )
        )
        .mappings()
        .one_or_none()
    )
    return Snapshot(**row) if row else None


async def rows(connection, query, **parameters):
    return (await connection.execute(text(query), parameters)).mappings().all()


@router.get("/overview")
async def overview(connection: Connection) -> Overview:
    snapshot = await published_snapshot(connection)
    if snapshot is None:
        return Overview(
            snapshot=None,
            visit_count=0,
            patient_count=0,
            revenue=0,
            visits_daily=[],
            visits_monthly=[],
            service_revenue=[],
            ltv_cohorts=[],
        )
    schema = snapshot_schema(snapshot.version)
    (totals,) = await rows(
        connection,
        f"""
        SELECT coalesce(sum(frequency), 0) AS visit_count, count(*) AS patient_count,
               coalesce(sum(monetary), 0) AS revenue
        FROM {schema}.mart_patient_features
    """,
    )
    return Overview(
        snapshot=snapshot,
        **totals,
        visits_daily=await rows(
            connection, f"SELECT * FROM {schema}.mart_visits_daily ORDER BY visit_date"
        ),
        visits_monthly=await rows(
            connection,
            f"""
            SELECT date_trunc('month', visit_date)::date AS month,
                   sum(visit_count) AS visit_count, sum(revenue) AS revenue
            FROM {schema}.mart_visits_daily GROUP BY 1 ORDER BY 1
        """,
        ),
        service_revenue=await rows(
            connection,
            f"""
            SELECT service_name, line_count, quantity::text AS quantity, revenue
            FROM {schema}.mart_service_revenue ORDER BY revenue DESC, service_name
        """,
        ),
        ltv_cohorts=await rows(
            connection, f"SELECT * FROM {schema}.mart_ltv_cohorts ORDER BY cohort_month"
        ),
    )


@router.get("/segments")
async def segments(connection: Connection, limit: Limit = 50, offset: Offset = 0) -> Segments:
    snapshot = await published_snapshot(connection)
    counts = []
    if snapshot:
        schema = snapshot_schema(snapshot.version)
        counts = await rows(
            connection,
            f"""
            SELECT segment_id, reason_code, count(*) AS patient_count
            FROM {schema}.mart_segment_memberships GROUP BY 1, 2 ORDER BY 1
        """,
        )
    return Segments(
        snapshot=snapshot,
        items=counts[offset : offset + limit],
        total=len(counts),
        limit=limit,
        offset=offset,
    )


PATIENT_WITH_MEMBERSHIPS = """
    SELECT f.*, coalesce((
        SELECT jsonb_agg(jsonb_build_object('segment_id', m.segment_id,
                                            'reason_code', m.reason_code) ORDER BY m.segment_id)
        FROM {schema}.mart_segment_memberships m WHERE m.patient_id = f.patient_id
    ), '[]'::jsonb) AS memberships
    FROM {schema}.mart_patient_features f
"""


@router.get("/patients", dependencies=[Depends(require_role(Role.operator))])
async def patients(
    connection: Connection,
    limit: Limit = 50,
    offset: Offset = 0,
    segment_id: SegmentId | None = None,
    search: Annotated[str | None, Query(max_length=120)] = None,
) -> Patients:
    snapshot = await published_snapshot(connection)
    if snapshot is None:
        return Patients(snapshot=None, items=[], total=0, limit=limit, offset=offset)
    schema = snapshot_schema(snapshot.version)
    conditions = []
    parameters = {}
    if segment_id:
        conditions.append(f"""
            EXISTS (SELECT 1 FROM {schema}.mart_segment_memberships m
                    WHERE m.patient_id = f.patient_id AND m.segment_id = :segment)
        """)
        parameters = {"segment": segment_id.value}
    if search and search.strip():
        conditions.append("strpos(lower(concat_ws(' ', f.surname, f.given_name)), lower(:search)) > 0")
        parameters["search"] = search.strip()
    criteria = " WHERE " + " AND ".join(conditions) if conditions else ""
    total = await connection.scalar(
        text(f"SELECT count(*) FROM {schema}.mart_patient_features f {criteria}"),
        parameters,
    )
    items = await rows(
        connection,
        PATIENT_WITH_MEMBERSHIPS.format(schema=schema)
        + criteria
        + " ORDER BY f.last_visit_date DESC, f.patient_id LIMIT :limit OFFSET :offset",
        limit=limit,
        offset=offset,
        **parameters,
    )
    return Patients(snapshot=snapshot, items=items, total=total, limit=limit, offset=offset)


@router.get("/patients/{patient_id}", dependencies=[Depends(require_role(Role.operator))])
async def patient(
    connection: Connection,
    patient_id: UUID,
    limit: Limit = 50,
    offset: Offset = 0,
) -> PatientDetail:
    snapshot = await published_snapshot(connection)
    if snapshot is None:
        raise HTTPException(404, "Пациент отсутствует в опубликованном срезе")
    schema = snapshot_schema(snapshot.version)
    features = await rows(
        connection,
        PATIENT_WITH_MEMBERSHIPS.format(schema=schema) + " WHERE f.patient_id = :patient",
        patient=patient_id,
    )
    if not features:
        raise HTTPException(404, "Пациент отсутствует в опубликованном срезе")
    visits = await rows(
        connection,
        f"""
        SELECT v.visit_id AS id, v.visit_date,
               CASE WHEN EXISTS (SELECT 1 FROM {schema}.stg_visit_services s
                                 WHERE s.visit_id = v.visit_id)
                    THEN v.revenue::text END AS revenue
        FROM {schema}.stg_visits v
        WHERE patient_id = :patient ORDER BY visit_date DESC, visit_id LIMIT :limit OFFSET :offset
    """,
        patient=patient_id,
        limit=limit,
        offset=offset,
    )
    consent_result = await connection.execute(
        text("SELECT granted, updated_at FROM messaging_consents WHERE patient_id = :id"), {"id": patient_id},
    )
    consent = consent_result.mappings().one_or_none()
    return PatientDetail(
        messaging_consent=consent["granted"] if consent is not None else None,
        consent_updated_at=consent["updated_at"] if consent is not None else None,
        snapshot=snapshot,
        **features[0],
        visits=Page[VisitSummary](
            items=visits,
            total=features[0]["frequency"],
            limit=limit,
            offset=offset,
        ),
    )
