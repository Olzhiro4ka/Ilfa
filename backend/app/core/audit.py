import json
from contextvars import ContextVar
from uuid import UUID

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection

audit_request_id: ContextVar[str | None] = ContextVar("audit_request_id", default=None)


async def record_action(
    connection: AsyncConnection, actor: str, action: str, entity_id: UUID,
    *, result: str = "success", details: dict[str, int] | None = None,
) -> None:
    await connection.execute(text("""
        INSERT INTO staff_audit (actor, action, entity_id, request_id, result, details)
        VALUES (:actor, :action, :id, :request_id, :result, CAST(:details AS jsonb))
    """), {
        "actor": actor, "action": action, "id": entity_id, "request_id": audit_request_id.get(),
        "result": result, "details": json.dumps(details or {}),
    })
