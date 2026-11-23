from datetime import datetime, timedelta
from enum import StrEnum
from typing import Protocol
from uuid import UUID, uuid5

from pydantic import AwareDatetime, BaseModel
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection


class Status(StrEnum):
    QUEUED = "queued"
    ACCEPTED = "accepted"
    DELIVERED = "delivered"
    FAILED = "failed"
    UNKNOWN = "unknown"
    SKIPPED = "skipped"


TRANSITIONS = {
    Status.QUEUED: {Status.ACCEPTED, Status.DELIVERED, Status.FAILED, Status.UNKNOWN},
    Status.UNKNOWN: {Status.ACCEPTED, Status.DELIVERED, Status.FAILED},
    Status.ACCEPTED: {Status.DELIVERED, Status.FAILED},
    Status.FAILED: {Status.DELIVERED},
    Status.DELIVERED: set(),
    Status.SKIPPED: set(),
}


class ProviderEvent(BaseModel):
    provider_event_id: UUID
    message_id: UUID
    status: Status
    occurred_at: AwareDatetime


class Provider(Protocol):
    async def submit(
        self, connection: AsyncConnection, idempotency_key: UUID, body: str
    ) -> tuple[ProviderEvent, ...]: ...


class DemoProvider:
    @staticmethod
    def event(key: UUID, status: Status, when: datetime, name: str) -> ProviderEvent:
        return ProviderEvent(
            provider_event_id=uuid5(key, name), message_id=key, status=status, occurred_at=when
        )

    async def submit(
        self, connection: AsyncConnection, idempotency_key: UUID, body: str
    ) -> tuple[ProviderEvent, ...]:
        key = idempotency_key
        submitted = await connection.scalar(
            text("""
            INSERT INTO demo_submissions (message_id, submitted_at)
            VALUES (:key, clock_timestamp())
            ON CONFLICT (message_id) DO UPDATE SET message_id = EXCLUDED.message_id
            RETURNING submitted_at
        """),
            {"key": key},
        )
        return self.initial_events(key, submitted)

    def initial_events(self, key: UUID, submitted: datetime) -> tuple[ProviderEvent, ...]:
        case = key.int % 5
        accepted = self.event(key, Status.ACCEPTED, submitted, "accepted")
        if case == 1:
            return (self.event(key, Status.FAILED, submitted, "rejected"),)
        if case == 2:
            return (self.event(key, Status.UNKNOWN, submitted, "timeout"),)
        delivered = self.event(key, Status.DELIVERED, submitted + timedelta(seconds=1), "delivery")
        if case == 3:
            return accepted, delivered, delivered
        if case == 4:
            return delivered, accepted
        return accepted, delivered

    def confirmation(self, key: UUID, submitted: datetime) -> tuple[ProviderEvent, ...]:
        return (
            self.event(key, Status.ACCEPTED, submitted + timedelta(seconds=1), "accepted"),
            self.event(key, Status.DELIVERED, submitted + timedelta(seconds=2), "delivery"),
        )
