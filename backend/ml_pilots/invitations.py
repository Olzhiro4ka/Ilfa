"""Train and evaluate the block ranker with grouped synthetic situations."""

import argparse
import json
from pathlib import Path
from random import Random

from sklearn.linear_model import LogisticRegression

from app.messaging.blocks import CHANNEL, LIMIT, OCCASION, ROLES, options, score

SEED = 41


def situations():
    rng = Random(SEED)
    families = list(range(120))
    rng.shuffle(families)
    for index, family in enumerate(families):
        split = "train" if index < 72 else "validation" if index < 96 else "test"
        if family >= 108:
            split = "unseen"
        for variation in range(4):
            facts = {
                "occasion": OCCASION if family % 11 else "unsupported",
                "channel": CHANNEL if family % 13 else "unsupported",
                "consent": family % 7 != 0,
                "name": "Имя" if variation != 3 and split != "unseen" else "",
                "address": "name" if family % 2 or split == "unseen" else "general",
                "booking": (None, False, True)[(family + variation) % 3],
            }
            if split != "unseen" and facts["address"] == "name" and not facts["name"]:
                facts["booking"] = None
            if split == "unseen":
                facts["booking"] = False
            choices = options(**facts)
            for choice in choices:
                references = {item.split("@")[0] for item in choice["blocks"]}
                expected = (
                    ("greeting-name" in references) == (facts["address"] == "name" and bool(facts["name"]))
                    and ("call-booking" in references) == (facts["booking"] is False)
                    and "return-short" in references
                    and ("wish-day" in references) == (facts["address"] == "name")
                )
                # Simulate a reviewer preference absent from the administrative facts.
                if family % 19 == 0:
                    expected = not expected
                choice["label"] = int(expected)
            yield split, facts, choices


def respects_rules(facts, choice):
    ids = [item.split("@")[0] for item in choice["blocks"]]
    prefixes = {"greeting": "greeting", "return": "body", "call": "action",
                "wish": "wish", "clinic": "signature"}
    roles = tuple(prefixes[item.split("-")[0]] for item in ids)
    return (
        facts["consent"] and facts["channel"] == CHANNEL and facts["occasion"] == OCCASION
        and facts["booking"] is not True and roles in (ROLES, (*ROLES[:3], ROLES[-1]))
        and (facts["booking"] is False or "call-booking" not in ids)
        and ("greeting-name" not in ids or (facts["address"] == "name" and facts["name"]))
        and not {"wish-day", "return-clinic", "call-details"} <= set(ids)
        and len(choice["text"]) <= LIMIT
    )


def evaluate(groups, model=None):
    picks = []
    violations = 0
    examples = {}
    for facts, choices in groups:
        chosen = max(choices, key=lambda option: score(model, option)) if model and choices else (
            choices[0] if choices else None
        )
        if chosen and (model is None or score(model, chosen) >= model["threshold"]):
            picks.append(chosen["label"])
            violations += not respects_rules(facts, chosen)
            kind = "correct" if chosen["label"] else "error"
            examples.setdefault(kind, {key: chosen[key] for key in ("blocks", "text")})
        else:
            examples.setdefault("refused", {
                "reason": "score_below_threshold" if chosen else "no_eligible_options",
                "consent": facts["consent"], "booking": facts["booking"],
            })
    return {
        "situations": len(groups), "first_pick": sum(picks) / len(groups),
        "coverage": len(picks) / len(groups),
        "precision": sum(picks) / len(picks) if picks else None,
        "rule_violations": violations,
        "examples": examples,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("artifact", type=Path)
    parser.add_argument("--evaluate", action="store_true", help="Evaluate a saved ranker")
    args = parser.parse_args()
    splits = {key: [] for key in ("train", "validation", "test", "unseen")}
    for split, facts, choices in situations():
        splits[split].append((facts, choices))
    if args.evaluate:
        model = json.loads(args.artifact.read_text(encoding="utf-8"))
    else:
        training = [choice for _, choices in splits["train"] for choice in choices]
        classifier = LogisticRegression(C=4, random_state=SEED)
        classifier.fit([choice["features"] for choice in training],
                       [choice["label"] for choice in training])
        model = {
            "version": "a05-blocks-logistic-1", "intercept": classifier.intercept_[0],
            "weights": classifier.coef_[0].tolist(),
        }
        thresholds = []
        for threshold in (0.2, 0.3, 0.4, 0.5, 0.6, 0.7):
            result = evaluate(splits["validation"], {**model, "threshold": threshold})
            if result["coverage"] >= 0.35:
                thresholds.append((result["precision"], result["coverage"], threshold))
        model["threshold"] = max(thresholds)[2]
        args.artifact.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        args.artifact.write_text(json.dumps(model, indent=2) + "\n", encoding="utf-8")
    for split in ("validation", "test", "unseen"):
        print(json.dumps({"split": split, "fixed": evaluate(splits[split]),
                          "logistic": evaluate(splits[split], model)}))


if __name__ == "__main__":
    main()
