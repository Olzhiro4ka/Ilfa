from uuid import UUID

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection


async def record_action(connection: AsyncConnection, actor: str, action: str, entity_id: UUID) -> None:
    await connection.execute(text("""
        INSERT INTO staff_audit (actor, action, entity_id) VALUES (:actor, :action, :id)
    """), {"actor": actor, "action": action, "id": entity_id})
