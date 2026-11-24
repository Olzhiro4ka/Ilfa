from collections import Counter
from datetime import timedelta
from decimal import Decimal
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncConnection

from .service import DEMO, campaign, rows


def percent(numerator: int, denominator: int) -> Decimal | None:
    if not denominator:
        return None
    return (Decimal(numerator) * 100 / denominator).quantize(Decimal("0.01"))


async def results(
    connection: AsyncConnection, campaign_id: UUID, margin: Decimal, cost: Decimal
) -> dict:
    record = await campaign(connection, campaign_id)
    start = record["window_start"]
    end = start + timedelta(days=record["window_days"]) if start else None
    audience = await rows(
        connection,
        """
        SELECT a.assignment, a.reason_code, m.status, m.skip_reason,
               EXISTS (
                   SELECT 1 FROM message_provider_events e
                   WHERE e.message_id = m.id AND e.status = 'accepted'
               ) AS accepted,
               (SELECT count(*) FROM visits v
                WHERE v.patient_id = a.patient_id
                  AND v.visit_date >= CAST(:start AS date)
                  AND v.visit_date < CAST(:end AS date)) AS visits
        FROM campaign_audience a
        LEFT JOIN messages m ON m.campaign_id = a.campaign_id AND m.patient_id = a.patient_id
        WHERE a.campaign_id = :id
    """,
        id=campaign_id,
        start=start,
        end=end,
    )

    groups = {}
    for assignment in ("treatment", "control"):
        members = [row for row in audience if row["assignment"] == assignment]
        returned = sum(row["visits"] > 0 for row in members)
        groups[assignment] = {
            "assigned": len(members),
            "visits": sum(row["visits"] for row in members),
            "returned_patients": returned,
            "return_rate_pct": percent(returned, len(members)) if start else None,
        }

    treatment_rate = groups["treatment"]["return_rate_pct"]
    control_rate = groups["control"]["return_rate_pct"]
    difference = None
    if treatment_rate is not None and control_rate is not None:
        treatment = groups["treatment"]
        control = groups["control"]
        difference = (
            100
            * (
                Decimal(treatment["returned_patients"]) / treatment["assigned"]
                - Decimal(control["returned_patients"]) / control["assigned"]
            )
        ).quantize(Decimal("0.01"))

    return {
        **DEMO,
        "campaign_id": campaign_id,
        "status": record["status"],
        "window_start": start,
        "window_end_exclusive": end,
        "metric_label": (
            "Доля вернувшихся по назначенным группам"
            if record["control_percent"]
            else "Визиты после кампании"
        ),
        "control_enabled": bool(record["control_percent"]),
        **groups,
        "difference_pp": difference,
        "reach": sum(row["status"] == "delivered" for row in audience),
        "accepted": sum(row["accepted"] for row in audience),
        "delivered": sum(row["status"] == "delivered" for row in audience),
        "message_status_counts": Counter(row["status"] for row in audience if row["status"]),
        "excluded_by_reason": Counter(
            row["reason_code"] for row in audience if row["assignment"] == "excluded"
        ),
        "skipped_by_reason": Counter(row["skip_reason"] for row in audience if row["skip_reason"]),
        "economics": {
            "label": "Сценарные допущения",
            "basis": "Наблюдаемые визиты группы отправки",
            "margin_per_visit": str(margin),
            "cost": str(cost),
            "scenario_net": str(margin * groups["treatment"]["visits"] - cost),
        },
    }
