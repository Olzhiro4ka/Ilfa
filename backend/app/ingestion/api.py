from collections.abc import AsyncIterator
from datetime import datetime
from typing import Annotated, Generic, Literal, TypeVar
from uuid import UUID

from fastapi import APIRouter, Depends, Query, Request
from pydantic import BaseModel
from starlette.datastructures import UploadFile
from starlette.formparsers import MultiPartException, MultiPartParser

from app.core.auth import Role, require_role
from app.db.database import engine

from .service import ImportErrorResponse, ImportService, Upload
from .storage import MAX_FILE_BYTES, MAX_FILES_PER_REQUEST, MAX_REQUEST_BYTES, S3Storage

router = APIRouter(prefix="/api/v1/imports", tags=["imports"])
Viewer = Annotated[Role, Depends(require_role(Role.viewer))]
Operator = Annotated[Role, Depends(require_role(Role.operator))]
Limit = Annotated[int, Query(ge=1, le=100)]
Offset = Annotated[int, Query(ge=0)]
Item = TypeVar("Item")


class ImportReference(BaseModel):
    import_id: UUID


class Progress(ImportReference):
    origin: Literal["api", "cli"]
    status: Literal[
        "uploading",
        "queued",
        "processing",
        "data_saved",
        "completed",
        "completed_with_errors",
        "failed",
    ]
    analytics_state: Literal["pending", "refreshing", "ready", "failed"]
    created_at: datetime
    total: int
    pending: int
    imported: int
    duplicate: int
    rejected: int
    needs_review: int


class FileProgress(BaseModel):
    file_id: UUID
    status: Literal["pending", "imported", "duplicate", "rejected", "needs_review"]
    reason_code: str | None


class Page(BaseModel, Generic[Item]):
    items: list[Item]
    total: int
    limit: int
    offset: int


class Report(BaseModel):
    counts: dict[str, int]
    reason_counts: dict[str, int]


async def import_service() -> AsyncIterator[ImportService]:
    database = engine()
    try:
        yield ImportService(database, S3Storage())
    finally:
        await database.dispose()


Service = Annotated[ImportService, Depends(import_service)]


@router.post("", status_code=201, response_model=ImportReference)
async def create(request: Request, role: Operator, service: Service, creation_key: UUID | None = None):
    return {"import_id": await service.create("api", request.state.actor, creation_key)}


@router.get("", response_model=Page[Progress])
async def list_imports(role: Viewer, service: Service, limit: Limit = 50, offset: Offset = 0):
    return await service.list(limit, offset)


@router.get("/{import_id}", response_model=Progress)
async def progress(import_id: UUID, role: Viewer, service: Service):
    return await service.get(import_id)


@router.get("/{import_id}/files", response_model=Page[FileProgress])
async def files(
    import_id: UUID, role: Viewer, service: Service, limit: Limit = 50, offset: Offset = 0
):
    return await service.list(limit, offset, import_id)


@router.get("/{import_id}/report", response_model=Report)
async def report(import_id: UUID, role: Viewer, service: Service):
    return await service.report(import_id)


class UploadBodyTooLarge(MultiPartException):
    pass


async def bounded_stream(request: Request):
    size = 0
    async for chunk in request.stream():
        size += len(chunk)
        if size > MAX_REQUEST_BYTES:
            raise UploadBodyTooLarge("upload limit exceeded")
        yield chunk


@router.post(
    "/{import_id}/files",
    status_code=201,
    response_model=list[FileProgress],
    openapi_extra={
        "requestBody": {
            "required": True,
            "content": {
                "multipart/form-data": {
                    "schema": {
                        "type": "object",
                        "required": ["files"],
                        "properties": {
                            "files": {
                                "type": "array",
                                "maxItems": MAX_FILES_PER_REQUEST,
                                "items": {"type": "string", "format": "binary"},
                            },
                        },
                    },
                }
            },
        }
    },
)
async def upload(import_id: UUID, request: Request, role: Operator, service: Service):
    if request.headers.get("content-type", "").split(";")[0].strip() != "multipart/form-data":
        raise ImportErrorResponse(422, "invalid_upload", "Ожидается multipart/form-data")
    parser = MultiPartParser(
        request.headers, bounded_stream(request), max_files=MAX_FILES_PER_REQUEST, max_fields=0
    )
    try:
        form = await parser.parse()
    except UploadBodyTooLarge:
        raise ImportErrorResponse(413, "upload_too_large", "Превышен размер запроса") from None
    except (ValueError, MultiPartException):
        raise ImportErrorResponse(422, "invalid_upload", "Некорректная загрузка") from None
    try:
        uploads = []
        for field, file in form.multi_items():
            if field != "files" or not isinstance(file, UploadFile):
                raise ImportErrorResponse(422, "invalid_upload", "Ожидаются файлы в поле files")
            uploads.append(Upload(file.filename or "", await file.read(MAX_FILE_BYTES + 1)))
        return await service.upload(import_id, uploads)
    finally:
        await form.close()


@router.post("/{import_id}/finalize", status_code=202, response_model=Progress)
async def finalize(import_id: UUID, request: Request, role: Operator, service: Service):
    await service.finalize(import_id, request.state.actor)
    return await service.get(import_id)
