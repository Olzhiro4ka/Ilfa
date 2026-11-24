import asyncio
from uuid import UUID, uuid4

from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse, PlainTextResponse
from pydantic import BaseModel
from starlette.exceptions import HTTPException as StarletteError

from app.analytics.api import router as analytics_router
from app.core.auth import Role, require_role
from app.db.database import check_revision
from app.ingestion.api import router as imports_router
from app.ingestion.service import ImportErrorResponse
from app.ingestion.storage import StorageUnavailable
from app.messaging.api import router as messaging_router


class Error(BaseModel):
    code: str
    message: str
    request_id: UUID


app = FastAPI(
    title="Ильфа",
    version="0.1.0",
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
    try:
        response = await call_next(request)
    except Exception:
        response = error(request, 500, "internal_error", "Внутренняя ошибка")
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


@app.get("/api/v1/session")
def session(role: Role = Depends(require_role(Role.viewer))) -> dict[str, str]:
    return {"role": role.name}


@app.exception_handler(ImportErrorResponse)
async def import_error(request: Request, exc: ImportErrorResponse):
    return error(request, exc.status, str(exc), exc.message)


@app.exception_handler(StorageUnavailable)
async def storage_error(request: Request, exc: StorageUnavailable):
    return error(request, 503, "storage_unavailable", "Хранилище временно недоступно")


app.include_router(imports_router, responses={409: {"model": Error}, 413: {"model": Error}})
app.include_router(analytics_router)
app.include_router(messaging_router, responses={409: {"model": Error}})
