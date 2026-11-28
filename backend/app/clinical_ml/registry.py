import json
from typing import Any, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel
from sqlalchemy import text
from starlette.concurrency import run_in_threadpool

from app.core.staff import admin, audit, connection, lock_admin

from .model_store import managed_file, managed_root, manifest_for, verify_version

router = APIRouter(prefix="/api/v1/models", dependencies=admin)


async def active_version(conn):
    return await conn.scalar(text("SELECT version FROM clinical_active_model WHERE singleton"))


def model_list():
    root = managed_root()
    models = []
    for path in root.iterdir():
        try:
            version = UUID(path.name)
            models.append(manifest_for(root, version))
        except (ValueError, FileNotFoundError, KeyError):
            continue
    return sorted(models, key=lambda item: item["trained_at"], reverse=True)


class ModelManifest(BaseModel):
    version: UUID
    trained_at: str
    algorithm: str
    feature_schema: int
    dataset_id: str
    revision: str
    observed_until: str | None


class ModelList(BaseModel):
    active: UUID | None
    versions: list[ModelManifest]


class EvaluationReport(BaseModel, extra="allow"):
    status: Literal["evaluated", "fresh_period_unavailable"]
    holdout: dict[str, Any] | None = None
    independent: dict[str, Any] | None = None


@router.get("", response_model=ModelList)
async def list_models(conn=Depends(connection, scope="function")):
    return {"active": await active_version(conn), "versions": await run_in_threadpool(model_list)}


@router.get("/{version}/report", response_model=EvaluationReport)
async def model_report(version: UUID):
    try:
        report = managed_file(managed_root(), version, "evaluation.json")
        document = json.loads(report.read_text())
        directory = managed_root() / "evaluations" / str(version)
        if directory.is_dir() and not directory.is_symlink() and not directory.parent.is_symlink():
            candidates = [item for item in directory.glob("*.json") if item.is_file() and not item.is_symlink()]
            if candidates:
                latest = json.loads(max(candidates, key=lambda item: item.stat().st_mtime_ns).read_text())
                document.update(status=latest["status"], independent=latest)
        return document
    except FileNotFoundError:
        raise HTTPException(404, "Отчёт не найден") from None


@router.post("/{version}/{operation}")
async def switch(
    version: UUID, operation: Literal["activate", "rollback"], request: Request,
    conn=Depends(connection, scope="function"),
):
    await lock_admin(conn, request)
    await conn.execute(text("SELECT pg_advisory_xact_lock(111002)"))
    if await active_version(conn) == version:
        return {"active": version}
    if operation == "rollback" and not await conn.scalar(text("""
        SELECT EXISTS (SELECT FROM staff_audit
        WHERE action IN ('model.activate', 'model.rollback') AND entity_id = :version)
    """), {"version": version}):
        raise HTTPException(409, "Эта версия ранее не активировалась")
    try:
        await run_in_threadpool(verify_version, managed_root(), version)
    except Exception:
        raise HTTPException(422, "Версия не прошла проверку") from None
    await conn.execute(text("""
        INSERT INTO clinical_active_model (version) VALUES (:version)
        ON CONFLICT (singleton) DO UPDATE SET
            version = excluded.version, activated_at = clock_timestamp()
    """), {"version": version})
    await audit(conn, request.state.actor, f"model.{operation}", version, request.state.request_id)
    return {"active": version}
