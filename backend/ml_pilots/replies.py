"""Rank administrative reply templates after checking structured eligibility."""

from itertools import product
from random import Random
from string import Formatter

from sklearn.feature_extraction import DictVectorizer
from sklearn.linear_model import LogisticRegression
from sklearn.pipeline import make_pipeline

from app.messaging.templates import active_template

CATEGORIES = {
    "booking": ("callback", "calendar", "steps"),
    "reschedule": ("callback", "calendar", "steps"),
    "preparation": ("steps", "callback", "checklist"),
    "billing": ("callback", "summary", "steps"),
}
CHANNELS = {"desk", "sms"}
SLOTS = {
    "callback": "clinic",
    "calendar": "appointment_slot",
    "steps": "clinic",
    "checklist": "checklist",
    "summary": "price_summary",
}
TEXTS = {
    "callback": "Свяжитесь с администратором ({clinic}).",
    "calendar": "Доступное время — {appointment_slot}.",
    "steps": "Порядок действий уточнит администратор ({clinic}).",
    "checklist": "Организационные сведения — {checklist}.",
    "summary": "Информация о стоимости — {price_summary}.",
}


def catalog():
    entries = []
    for category, styles in CATEGORIES.items():
        for priority, style in enumerate(styles):
            entries.append(
                {
                    "key": f"synthetic-{category}-{style}",
                    "version": 2,
                    "active": True,
                    "category": category,
                    "style": style,
                    "priority": priority,
                    "channels": sorted(CHANNELS),
                    "text": TEXTS[style],
                    "allowed_slots": [SLOTS[style]],
                    "synthetic": True,
                }
            )
    entries.append({**entries[0], "version": 1, "active": False})
    outbound = active_template()
    entries.append(
        {
            "key": outbound["id"],
            "version": outbound["version"],
            "active": True,
            "category": "outbound-campaign",
            "channels": ["demo"],
            "synthetic": False,
            "allowed_slots": outbound["allowed_slots"],
            "text": outbound["text"],
        }
    )
    return entries


def required_slots(template):
    return {field for _, field, _, _ in Formatter().parse(template["text"]) if field is not None}


def eligible(context, entries):
    if (
        context.get("category") not in tuple(CATEGORIES)
        or context.get("channel") not in tuple(CHANNELS)
        or context.get("visit_type") not in ("first", "repeat")
        or type(context.get("booked")) is not bool
        or context.get("need") not in (*SLOTS, "unsupported")
        or not isinstance(context.get("slots"), list)
        or not all(isinstance(slot, str) for slot in context["slots"])
        or (context["category"] == "reschedule" and not context["booked"])
        or (context["channel"] == "sms" and context.get("consent") is not True)
    ):
        return []
    available = set(context["slots"])
    return [
        entry
        for entry in entries
        if entry["active"]
        and entry["category"] == context["category"]
        and context["channel"] in entry["channels"]
        and required_slots(entry) <= (available & set(entry["allowed_slots"]))
    ]


def identity(entry):
    return f"{entry['key']}@{entry['version']}"


def preferred(context, entries):
    """Independent synthetic rubric for acceptable first recommendations."""
    acceptable = {context["need"]}
    if context["need"] == "steps" and context["visit_type"] == "repeat" and not context["booked"]:
        acceptable.add("callback")
    if context["need"] == "callback" and context["category"] == "preparation" and context["booked"]:
        acceptable.add("steps")
    return [identity(entry) for entry in entries if entry["style"] in acceptable]


def generate(seed):
    rng = Random(seed)
    entries = catalog()
    parts = {key: [] for key in ("train", "validation", "test", "unseen")}
    families = list(
        product(CATEGORIES, ("first", "repeat"), (False, True), (*SLOTS, "unsupported"))
    )
    rng.shuffle(families)
    ordinary = 0
    for category, visit_type, booked, need in families:
        if visit_type == "first" and booked and need == "calendar":
            split = "unseen"
        else:
            bucket = ordinary % 10
            split = "train" if bucket < 6 else "validation" if bucket < 8 else "test"
            ordinary += 1
        family = f"{category}/{visit_type}/{booked}/{need}"
        for variant in range(16):
            slots = [slot for slot in sorted(set(SLOTS.values())) if rng.random() < 0.8]
            context = {
                "category": category,
                "visit_type": visit_type,
                "booked": booked,
                "need": need,
                "channel": "desk" if variant % 2 == 0 else "sms",
                "consent": rng.random() < 0.8,
                "slots": slots,
            }
            allowed = eligible(context, entries)
            parts[split].append(
                {"family": family, "context": context, "acceptable": preferred(context, allowed)}
            )
    return {"catalog": entries, "splits": parts}


def pair(context, entry):
    return {
        "category": context["category"],
        "visit_type": context["visit_type"],
        "booked": context["booked"],
        "need": context["need"],
        "style": entry["style"],
        "matches_requested_format": context["need"] == entry["style"],
        "style_by_visit": f"{entry['style']}/{context['visit_type']}",
        "style_by_need": f"{entry['style']}/{context['need']}",
        "style_by_booking": f"{entry['style']}/{context['booked']}",
    }


def recommend(artifact, context, threshold=None, baseline=False):
    entries = eligible(context, artifact["catalog"])
    if not entries:
        return {
            "manual_review": True,
            "reason": "нет допустимого шаблона или недостаточно контекста",
        }
    if baseline:
        entry = min(entries, key=lambda template: (template["priority"], identity(template)))
    else:
        scores = artifact["model"].predict_proba([pair(context, entry) for entry in entries])[:, 1]
        index = scores.argmax()
        entry, score = entries[index], float(scores[index])
        if score < (artifact["threshold"] if threshold is None else threshold):
            return {
                "manual_review": True,
                "reason": "оценка модели ниже порога",
                "score": round(score, 6),
            }
    return {
        "manual_review": False,
        "key": entry["key"],
        "version": entry["version"],
        "reason": f"категория {context['category']}, канал {context['channel']}, "
        f"доступны слоты {', '.join(sorted(required_slots(entry)))}",
    }


def outcomes(artifact, situations, **options):
    records = []
    for situation in situations:
        context = situation["context"]
        result = recommend(artifact, context, **options)
        key = None if result["manual_review"] else identity(result)
        allowed = {identity(entry) for entry in eligible(context, artifact["catalog"])}
        records.append(
            (key, key in situation["acceptable"], key is not None and key not in allowed)
        )
    return records


def summarize(records):
    recommended = sum(key is not None for key, _, _ in records)
    correct = sum(hit for _, hit, _ in records)
    return {
        "n": len(records),
        "correct_top1_all": round(correct / len(records), 6),
        "coverage": round(recommended / len(records), 6),
        "precision_when_recommended": round(correct / recommended, 6) if recommended else None,
        "constraint_violations": sum(violation for _, _, violation in records),
    }


def train(data):
    x, y = [], []
    for situation in data["splits"]["train"]:
        for entry in eligible(situation["context"], data["catalog"]):
            x.append(pair(situation["context"], entry))
            y.append(int(identity(entry) in situation["acceptable"]))
    model = make_pipeline(DictVectorizer(), LogisticRegression(max_iter=1000, random_state=57))
    model.fit(x, y)
    artifact = {"model": model, "catalog": data["catalog"], "training_pairs": len(y)}
    scores = {}
    for threshold in (0.35, 0.5, 0.65, 0.8, 0.9, 0.95, 1.0):
        records = outcomes(artifact, data["splits"]["validation"], threshold=threshold)
        scores[threshold] = summarize(records)
    feasible = [t for t, m in scores.items() if (m["precision_when_recommended"] or 0) >= 0.9]
    threshold = max(feasible, key=lambda t: (scores[t]["correct_top1_all"], t)) if feasible else 1.0
    splits = {
        name: {
            "n": len(data["splits"][name]),
            "families": len({s["family"] for s in data["splits"][name]}),
        }
        for name in ("train", "validation")
    }
    return {**artifact, "threshold": threshold, "splits": splits, "validation": scores[threshold]}


def evaluate(artifact, data):
    return {
        split: {
            "families": len({situation["family"] for situation in situations}),
            "without_acceptable_template": sum(
                not situation["acceptable"] for situation in situations
            ),
            "heuristic": summarize(outcomes(artifact, situations, baseline=True)),
            "logistic": summarize(outcomes(artifact, situations)),
        }
        for split in ("test", "unseen")
        for situations in [data["splits"][split]]
    }
