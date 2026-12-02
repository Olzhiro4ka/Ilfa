from datetime import date

import pytest

from app.clinical_ml.api import draft_for
from app.invitations.rules import Facts


@pytest.mark.parametrize(
    ("frequency", "last_visit", "hygiene", "expected"),
    [
        (1, date(2026, 1, 5), None, "lapsed-first-visit-blocks"),
        (4, date(2026, 1, 5), None, "repeat-visit-follow-up"),
        (4, date(2026, 11, 29), ("hygiene-visit", date(2026, 1, 5)), "hygiene"),
        (2, date(2026, 11, 29), None, "last-visit"),
    ],
)
def test_patient_draft_uses_visit_facts_without_consent(frequency, last_visit, hygiene, expected):
    facts = Facts(
        today=date(2026, 12, 2), last_visit=("visit", last_visit), last_hygiene=hygiene,
        plans={}, consent="missing", booked_kinds=frozenset(), booking_known=False,
        last_accepted=None, consumed=frozenset(),
    )
    draft, reason = draft_for({"given_name": "Учебный", "frequency": frequency}, facts)
    assert reason is None
    assert draft is not None
    assert draft.template_id == expected
    assert draft.text.startswith("Здравствуйте, Учебный!")
