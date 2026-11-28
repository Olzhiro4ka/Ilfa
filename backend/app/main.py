import asyncio
from uuid import UUID, uuid4

from fastapi import Depends, FastAPI, HTTPException, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse, PlainTextResponse
from pydantic import BaseModel
from starlette.exceptions import HTTPException as StarletteError

from app.analytics.api import router as analytics_router
from app.clinical_ml.api import router as clinical_tools_router
from app.clinical_ml.registry import router as registry_router
from app.core.audit import audit_request_id
from app.core.auth import (
    DEMO_USERS,
    SESSION_COOKIE,
    SESSION_SECONDS,
    Role,
    check_origin,
    check_proxy,
    demo_enabled,
    issue_session,
    production_enabled,
    require_role,
)
from app.core.staff import router as staff_router
from app.db.database import check_revision
from app.ingestion.api import router as imports_router
from app.ingestion.service import ImportErrorResponse
from app.ingestion.storage import StorageUnavailable
from app.invitations.api import router as invitations_router
from app.messaging.api import router as messaging_router
from app.messaging.invitations import InvitationConflict


class Error(BaseModel):
    code: str
    message: str
    request_id: UUID


app = FastAPI(
    title="Ильфа",
    version="0.1.0",
    description=(
        "В рабочем режиме для запросов, изменяющих состояние, требуется заголовок "
        "Origin, совпадающий с адресом кабинета. Это касается и входа в кабинет."
    ),
    responses={n: {"model": Error} for n in (401, 403, 404, 422, 500, 503)},
)


def error(request, status, code, message):
    return JSONResponse(
        {"code": code, "message": message, "request_id": request.state.request_id},
        status_code=status,
    )


@app.middleware("http")
async def correlate(request: Request, call_next):
    try:
        request.state.request_id = str(UUID(request.headers.get("X-Request-ID", "")))
    except ValueError:
        request.state.request_id = str(uuid4())
    token = audit_request_id.set(request.state.request_id)
    try:
        response = await call_next(request)
    except Exception:
        response = error(request, 500, "internal_error", "Внутренняя ошибка")
    finally:
        audit_request_id.reset(token)
    response.headers["X-Request-ID"] = request.state.request_id
    return response


@app.exception_handler(StarletteError)
async def http_error(request: Request, exc: StarletteError):
    return error(request, exc.status_code, f"http_{exc.status_code}", exc.detail)


@app.exception_handler(RequestValidationError)
async def invalid(request: Request, exc: RequestValidationError):
    return error(request, 422, "validation_error", "Проверьте параметры запроса")


@app.get("/health/live")
def live() -> dict[str, str]:
    return {"status": "ok"}


@app.get("/health/ready")
async def ready() -> dict[str, str]:
    try:
        current = await asyncio.wait_for(check_revision(), timeout=3)
    except Exception:
        current = False
    if not current:
        raise HTTPException(503, "База данных или миграции не готовы")
    return {"status": "ready"}


@app.get("/metrics", response_class=PlainTextResponse)
def metrics():
    return "# TYPE ilfa_api_up gauge\nilfa_api_up 1\n"


class StaffSession(BaseModel):
    role: str
    employee_id: str | None = None
    employee_login: str | None = None
    local_demo: bool = False
    password_change_required: bool = False
    production: bool = False


class DemoLogin(BaseModel):
    employee_id: str


@app.get("/api/v1/session", response_model=StaffSession, response_model_exclude_defaults=True)
def session(request: Request, role: Role = Depends(require_role(Role.viewer))) -> StaffSession:
    return StaffSession(
        role=role.name, employee_id=request.state.actor, local_demo=demo_enabled(),
        production=production_enabled(), employee_login=getattr(request.state, "employee_login", None),
        password_change_required=getattr(request.state, "password_change_required", False),
    )


@app.post("/api/v1/session/demo-login", response_model=StaffSession)
def demo_login(body: DemoLogin, request: Request, response: Response) -> StaffSession:
    check_proxy(request)
    check_origin(request)
    if not demo_enabled():
        raise HTTPException(404, "Локальный вход отключён")
    role = DEMO_USERS.get(body.employee_id)
    if role is None:
        raise HTTPException(422, "Неизвестная демонстрационная личность")
    response.set_cookie(
        SESSION_COOKIE, issue_session(body.employee_id), max_age=SESSION_SECONDS,
        httponly=True, samesite="strict", path="/api/v1",
    )
    response.headers["Cache-Control"] = "no-store"
    return StaffSession(role=role.name, employee_id=body.employee_id, local_demo=True)


@app.post("/api/v1/session/demo-logout")
def demo_logout(request: Request, response: Response) -> dict[str, bool]:
    check_proxy(request)
    check_origin(request)
    if not demo_enabled():
        raise HTTPException(404, "Локальный вход отключён")
    response.delete_cookie(SESSION_COOKIE, path="/api/v1", httponly=True, samesite="strict")
    return {"signed_out": True}


@app.exception_handler(ImportErrorResponse)
async def import_error(request: Request, exc: ImportErrorResponse):
    return error(request, exc.status, str(exc), exc.message)


@app.exception_handler(InvitationConflict)
async def invitation_error(request: Request, exc: InvitationConflict):
    return error(request, 409, exc.code, str(exc))


@app.exception_handler(StorageUnavailable)
async def storage_error(request: Request, exc: StorageUnavailable):
    return error(request, 503, "storage_unavailable", "Хранилище временно недоступно")


app.include_router(imports_router, responses={409: {"model": Error}, 413: {"model": Error}})
app.include_router(analytics_router)
app.include_router(clinical_tools_router)
app.include_router(messaging_router, responses={409: {"model": Error}})
app.include_router(invitations_router, responses={409: {"model": Error}})

app.include_router(staff_router)
app.include_router(registry_router)
