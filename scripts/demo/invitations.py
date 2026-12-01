"""Seed explicitly synthetic invitation facts in the bound local demo only."""

import asyncio
import os
from datetime import datetime, timedelta
from uuid import NAMESPACE_URL, uuid5
from zoneinfo import ZoneInfo

from sqlalchemy import text

from app.analytics.refresh import refresh
from app.db.database import engine
from app.invitations.service import lock_patient

SOURCE = "ilfa-invitation-demo"
CASES = (
    ("general", "Приглашение"),
    ("control", "Контроль"),
    ("maintenance", "Поддержка"),
    ("exam", "Осмотр"),
    ("hygiene", "Гигиена"),
)


async def seed():
    if os.getenv("ILFA_LOCAL_SESSIONS") != "1":
        raise RuntimeError("The invitation seed requires local demo sessions")
    today = datetime.now(ZoneInfo("Europe/Moscow")).date()
    db = engine()
    try:
        for kind, name in CASES:
            async with db.begin() as connection:
                patient = uuid5(NAMESPACE_URL, f"{SOURCE}/patient/{kind}")
                visit = uuid5(NAMESPACE_URL, f"{SOURCE}/visit/{kind}")
                params = {
                    "patient": patient,
                    "visit": visit,
                    "source": SOURCE,
                    "name": name,
                    "kind": kind,
                    "visit_date": today - timedelta(days=180 if kind in {"general", "hygiene"} else 15),
                    "today": today,
                }
                await connection.execute(text("""
                    INSERT INTO patients (id, source_system, matching_name, surname, given_name, phone)
                    VALUES (:patient, :source, :name, 'Синтетика', :name, '+70000000000')
                    ON CONFLICT (id) DO NOTHING
                """), params)
                await lock_patient(connection, patient)
                await connection.execute(text("""
                    INSERT INTO visits (
                        id, patient_id, source_system, visit_number_candidate, visit_date, revenue
                    )
                    VALUES (:visit, :patient, :source, :kind, :visit_date, 0)
                    ON CONFLICT (id) DO NOTHING
                """), params)
                await connection.execute(text("""
                    INSERT INTO messaging_consents (patient_id, granted, updated_by)
                    VALUES (:patient, true, :source)
                    ON CONFLICT (patient_id) DO NOTHING
                """), params)
                if kind in {"control", "maintenance", "exam"}:
                    await connection.execute(text("""
                        INSERT INTO invitation_demo_plans (patient_id, kind, due_date)
                        VALUES (:patient, :kind, :today)
                        ON CONFLICT (patient_id, kind) DO NOTHING
                    """), params)
                if kind == "hygiene":
                    await connection.execute(text("""
                        INSERT INTO visit_services (
                            visit_id, line_number, name, doctor, quantity, unit_price, amount
                        )
                        VALUES (:visit, 1, 'Профессиональная гигиена полости рта', 'Демо', 1, 0, 0)
                        ON CONFLICT (visit_id, line_number) DO NOTHING
                    """), params)
        async with db.begin() as connection:
            await refresh(connection, db)
    finally:
        await db.dispose()
    print("Synthetic invitation examples prepared.")


if __name__ == "__main__":
    asyncio.run(seed())
