from datetime import date, timedelta

import pytest

from app.clinical_ml import visits
from ml_pilots import replies

CUT = date(2025, 1, 1)


def visit(day, amount="1200.00"):
    return [(CUT + timedelta(days=day)).isoformat(), amount]


@pytest.mark.parametrize(("next_visit", "label"), [(1, 1), (90, 1), (91, 0)])
def test_visit_label_boundaries(next_visit, label):
    features, outcome = visits.snapshot([visit(0), visit(next_visit)], CUT, CUT + visits.WINDOW)
    assert outcome == label
    assert features == [0, 1, 1200, None]


def test_incomplete_observation_even_with_known_positive():
    assert visits.snapshot([visit(0), visit(1)], CUT, CUT + timedelta(days=89)) is None


def test_future_visits_cannot_affect_features():
    history = [visit(-30), visit(-10), visit(0)]
    changed = history + [visit(2, "9000000.00"), visit(3)]
    assert visits.snapshot(changed, CUT)[0] == visits.snapshot(history, CUT)[0] == [0, 3, 3600, 15]
    assert visits.snapshot([visit(1)], CUT, CUT + visits.WINDOW) is None


def test_time_periods_are_purged():
    periods = list(visits.CUTS.values())
    for left, right in zip(periods, periods[1:]):
        assert date.fromisoformat(left[-1]) + visits.WINDOW < date.fromisoformat(right[0])
    assert date.fromisoformat(periods[-1][-1]) + visits.WINDOW <= visits.END


def test_reply_holdouts_and_label_variety():
    splits = replies.generate(5707)["splits"]
    family_sets = [{s["family"] for s in scenarios} for scenarios in splits.values()]
    assert sum(map(len, family_sets)) == len(set.union(*family_sets))
    unseen = {s["family"].split("/", 1)[1] for s in splits["unseen"]}
    assert unseen == {"first/True/calendar"}
    assert all(s["family"].split("/", 1)[1] not in unseen for s in splits["train"])
    assert any(len(s["acceptable"]) > 1 for s in splits["test"])
    assert any(not s["acceptable"] for s in splits["test"])


@pytest.mark.parametrize(
    "override",
    [
        {"channel": "sms", "consent": False},
        {"category": "clinical"},
        {"category": "outbound-campaign", "channel": "demo"},
        {"slots": []},
        {"booked": None},
        {"category": "reschedule"},
    ],
)
def test_manual_review_for_ineligible_context(override):
    context = {
        "category": "booking",
        "channel": "desk",
        "visit_type": "repeat",
        "booked": False,
        "need": "calendar",
        "slots": ["clinic", "appointment_slot"],
    }
    artifact = {"catalog": replies.catalog()}
    assert replies.recommend(artifact, context | override)["manual_review"]


def test_active_version_and_required_slots():
    context = {
        "category": "booking",
        "channel": "sms",
        "consent": True,
        "visit_type": "repeat",
        "booked": False,
        "need": "calendar",
        "slots": ["clinic"],
    }
    allowed = replies.eligible(context, replies.catalog())
    assert allowed
    assert all(entry["version"] == 2 and entry["synthetic"] for entry in allowed)
    assert all(entry["style"] != "calendar" for entry in allowed)


def test_trained_visit_model_scores_single_visit():
    artifact = visits.train(visits.generate(4107, count=300))
    assert 0 <= visits.predict(artifact, [visit(-5)], CUT)["probability"] <= 1


def test_trained_reply_model_respects_constraints():
    data = replies.generate(5707)
    artifact = replies.train(data)
    results = replies.evaluate(artifact, data)
    assert any(result["logistic"]["coverage"] > 0 for result in results.values())
    for result in results.values():
        for method in ("heuristic", "logistic"):
            assert result[method]["constraint_violations"] == 0


def test_clinic_cutoffs_leave_three_complete_windows():
    from app.clinical_ml.train import prepare_cuts

    cuts = prepare_cuts(date(2025, 10, 1), date(2026, 9, 30))
    assert cuts == {
        "train": ["2026-01-01"],
        "validation": ["2026-04-02"],
        "test": ["2026-07-02"],
    }
    with pytest.raises(ValueError):
        prepare_cuts(date(2026, 5, 1), date(2026, 9, 30))


def test_draft_blocks_stale_occasion_and_missing_consent():
    from app.clinical_ml.api import draft_for

    state = {
        "granted": True,
        "frequency": 1,
        "recency_days": 180,
        "occasion_current": True,
        "given_name": "Анна",
    }
    draft, reason = draft_for(state)
    assert reason is None
    assert draft.version == 1
    assert draft.text.startswith("Здравствуйте, Анна!")
    assert draft.blocks[0] == "greeting-name@1"
    for change in ({"granted": None}, {"occasion_current": False}, {"recency_days": 179}):
        draft, reason = draft_for(state | change)
        assert draft is None and reason


def test_service_features_and_return_without_service_lines():
    from math import isnan

    from app.clinical_ml.selection import dataset, features

    cutoff = date(2026, 4, 2)
    history = [["2026-04-02", None], ["2026-07-01", None]]
    vector, label = dataset({"synthetic": history}, cutoff, date(2026, 7, 1))["synthetic"]
    assert vector[:3] == [0, 1, 0]
    assert isnan(vector[3]) and isnan(vector[7])
    assert vector[4:7] == [1, 1, 1]
    assert vector[8] == 1 and label == 1
    served = features(history, cutoff)
    assert served[:3] == vector[:3] and served[4:7] == vector[4:7]


def test_invitation_filters_consent_and_missing_fields():
    from app.messaging.blocks import CHANNEL, OCCASION, options

    facts = {"occasion": OCCASION, "channel": CHANNEL, "consent": True, "address": "name"}
    assert not options(**(facts | {"consent": False}))
    assert not options(**facts, booking=True)
    choices = options(**facts)
    assert choices
    for choice in choices:
        assert "greeting-general@1" in choice["blocks"]
        assert "call-booking@1" not in choice["blocks"]
        assert not {"wish-day@1", "return-clinic@1", "call-details@1"} <= set(choice["blocks"])
