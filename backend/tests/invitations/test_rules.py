from dataclasses import replace
from datetime import date, timedelta

import pytest

from app.invitations import rules

TODAY = date(2026, 11, 26)


def baseline(**updates):
    return replace(rules.Facts(
        today=TODAY,
        last_visit=("visit", TODAY - timedelta(days=180)),
        last_hygiene=None,
        plans={},
        consent="granted",
        booked_kinds=frozenset(),
        booking_known=False,
        last_accepted=None,
        consumed=frozenset(),
    ), **updates)


@pytest.mark.parametrize(("age", "kinds"), [(179, []), (180, ["general"])])
def test_visit_without_services_at_boundary(age, kinds):
    facts = baseline(last_visit=("empty-visit", TODAY - timedelta(days=age)))
    candidates, _ = rules.choose(facts)
    assert [candidate.kind for candidate in candidates] == kinds


def test_unknown_visit_date_and_no_individual_plan():
    assert rules.choose(baseline(last_visit=None)) == ([], rules.OUTDATED)


def test_confirmed_plans_override_recency_and_rank_in_order():
    candidates, _ = rules.choose(baseline(
        last_hygiene=("hygiene-visit", TODAY - timedelta(days=181)),
        plans={"exam": TODAY, "maintenance": TODAY, "control": TODAY},
    ))
    assert [candidate.kind for candidate in candidates] == [
        "control", "maintenance", "exam", "hygiene", "general",
    ]
    assert candidates[0].fact_date == candidates[0].due_date == TODAY
    assert candidates[0].public()["rule_version"] == 1


def test_future_hygiene_plan_overrides_180_day_calculation():
    facts = baseline(
        last_hygiene=("old", TODAY - timedelta(days=200)),
        plans={"hygiene": TODAY + timedelta(days=1)},
    )
    assert [candidate.kind for candidate in rules.choose(facts)[0]] == ["general"]
    due, _ = rules.choose(replace(facts, today=TODAY + timedelta(days=1)))
    assert due[0].kind == "hygiene"
    assert due[0].due_date == TODAY + timedelta(days=1)


def test_repeat_hygiene_resets_due_date():
    old = baseline(last_hygiene=("first", TODAY - timedelta(days=180)))
    repeated = replace(old, last_hygiene=("repeat", TODAY), last_visit=("repeat", TODAY))
    assert [candidate.kind for candidate in rules.choose(old)[0]] == ["hygiene", "general"]
    assert rules.choose(repeated) == ([], rules.OUTDATED)


@pytest.mark.parametrize(("consent", "reason"), [
    ("missing", rules.CONSENT_MISSING), ("revoked", rules.CONSENT_REVOKED),
])
def test_consent_is_required(consent, reason):
    assert rules.choose(baseline(consent=consent)) == ([], reason)


def test_booking_and_recent_contact():
    facts = baseline(plans={"control": TODAY})
    assert rules.choose(replace(facts, booked_kinds=frozenset({"control", "general"}))) == (
        [], rules.BOOKING_MATCH,
    )
    last_accepted = TODAY - timedelta(days=29)
    candidates, blocked = rules.choose(replace(facts, last_accepted=last_accepted))
    assert [candidate.kind for candidate in candidates] == ["control", "general"]
    assert blocked == rules.RECENT_CONTACT
    assert rules.choose(baseline(last_accepted=last_accepted)) == ([], rules.RECENT_CONTACT)
    assert rules.choose(replace(facts, last_accepted=last_accepted - timedelta(days=1)))[1] is None


def test_previously_prepared_occasion_does_not_repeat_after_submission():
    facts = baseline()
    candidate = rules.choose(facts)[0][0]
    assert rules.choose(replace(facts, consumed=frozenset({candidate.key}))) == (
        [], rules.OUTDATED,
    )


def test_plain_drafts_use_only_versioned_safe_blocks():
    for kind in rules.RULES:
        draft = rules.render(kind)
        assert draft["channel"] == "demo"
        assert draft["blocks"][-1] == {"id": "clinic-signature", "version": 2}
        assert "Здравствуйте!" in draft["text"]
    assert rules.RULES["general"].body.text in rules.render("general")["text"]
    assert "По вашему плану" in rules.render("hygiene", planned=True)["text"]
    assert "по вашему плану" not in rules.render("hygiene")["text"]
    assert rules.render("control", "  Анна  ")["text"].startswith("Здравствуйте, Анна!")
    assert rules.render("control", " ")["text"].startswith("Здравствуйте!")


@pytest.mark.parametrize("kind", rules.PAST_PLAN)
def test_past_plan_has_its_own_message(kind):
    past = rules.render(kind, planned=True, past_plan=True)
    assert past["text"] != rules.render(kind, planned=True)["text"]
    assert past["blocks"][1]["id"] == rules.PAST_PLAN[kind].id


def test_one_occasion_has_three_stable_preview_texts():
    drafts = [rules.render("exam", key=str(i)) for i in range(24)]
    assert len({item["text"] for item in drafts}) == 3
    assert len({item["blocks"][1]["id"] for item in drafts}) == 3
    assert drafts[7] == rules.render("exam", key="7")
