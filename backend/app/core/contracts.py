from datetime import date
from enum import StrEnum
from typing import Annotated
from uuid import UUID

from pydantic import AwareDatetime, BaseModel, Field, StringConstraints, field_validator

Money = Annotated[str, StringConstraints(pattern=r"^-?[0-9]+\.[0-9]{2}$")]


class ImportState(StrEnum):
    uploading = "uploading"
    queued = "queued"
    processing = "processing"
    data_saved = "data_saved"
    completed = "completed"
    completed_with_errors = "completed_with_errors"
    failed = "failed"


class FileState(StrEnum):
    pending = "pending"
    imported = "imported"
    duplicate = "duplicate"
    rejected = "rejected"
    needs_review = "needs_review"


class AnalyticsState(StrEnum):
    pending = "pending"
    refreshing = "refreshing"
    ready = "ready"
    failed = "failed"


class CampaignState(StrEnum):
    draft = "draft"
    approved = "approved"
    running = "running"
    completed = "completed"
    failed = "failed"
    cancelled = "cancelled"


class MessageState(StrEnum):
    queued = "queued"
    accepted = "accepted"
    delivered = "delivered"
    failed = "failed"
    unknown = "unknown"
    skipped = "skipped"


class ImportSummary(BaseModel):
    import_id: UUID
    status: ImportState
    total: int = Field(ge=0)
    counts: dict[FileState, Annotated[int, Field(ge=0)]]
    analytics_state: AnalyticsState


class VisitSummary(BaseModel):
    id: UUID
    visit_date: date
    revenue: Money | None


class ProviderEvent(BaseModel):
    provider: str
    provider_event_id: str
    message_id: UUID
    status: MessageState
    occurred_at: AwareDatetime
    received_at: AwareDatetime

    @field_validator("occurred_at", "received_at")
    @classmethod
    def utc(cls, value):
        from datetime import UTC

        return value.astimezone(UTC)


class Page[T](BaseModel):
    items: list[T]
    total: int = Field(ge=0)
    limit: int = Field(gt=0)
    offset: int = Field(ge=0)
