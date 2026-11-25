"""Run the pilots from the backend directory with uv run --group ml."""

import argparse
import json
from datetime import UTC, date, datetime
from pathlib import Path

import joblib

from app.clinical_ml import visits
from ml_pilots import replies

ARTIFACTS = Path(__file__).resolve().parents[2] / ".ml-pilots"
SEEDS = {"visits": 4107, "shift": 4108, "replies": 5707}
VERSIONS = {"visits": "visits-logistic-v1", "replies": "replies-logistic-v1"}


def read_json(path):
    return json.loads(path.read_text(encoding="utf-8"))


def write_json(path, payload):
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def generate(name):
    if name == "visits":
        return {
            "primary": visits.generate(SEEDS[name]),
            "shift": visits.generate(SEEDS["shift"], shift=True),
        }
    return replies.generate(SEEDS[name])


def demo(name, artifact, data):
    if name == "visits":
        fresh = visits.generate(4199, shift=True, count=8)
        cutoff = date(2025, 11, 1)
        return [
            visits.predict(artifact, history, cutoff)
            for history in fresh.values()
            if visits.snapshot(history, cutoff)
        ][:4]
    results = {}
    for situation in data["splits"]["test"] + data["splits"]["unseen"]:
        output = replies.recommend(artifact, situation["context"])
        if output["manual_review"]:
            kind = "low_score" if "score" in output else "filtered"
        elif replies.identity(output) in situation["acceptable"]:
            kind = "correct"
        else:
            kind = "error"
        results.setdefault(kind, {**situation, "output": output})
    for situation in data["splits"]["test"]:
        output = replies.recommend(artifact, situation["context"], baseline=True)
        if not output["manual_review"] and replies.identity(output) not in situation["acceptable"]:
            results["heuristic_error"] = {**situation, "output": output}
            break
    fresh = {
        "category": "booking",
        "visit_type": "repeat",
        "booked": False,
        "need": "calendar",
        "channel": "desk",
        "slots": ["clinic", "appointment_slot"],
    }
    results["fresh"] = {"context": fresh, "output": replies.recommend(artifact, fresh)}
    return results


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("pilot", choices=tuple(VERSIONS))
    parser.add_argument("action", choices=("generate", "train", "evaluate", "demo", "predict"))
    parser.add_argument("--input", type=Path, help="Synthetic JSON input for predict")
    args = parser.parse_args()
    if args.action == "predict" and args.input is None:
        parser.error("predict requires --input")
    name = args.pilot
    directory = ARTIFACTS / name
    directory.mkdir(parents=True, exist_ok=True)
    data_path = directory / "synthetic.json"
    model_path = directory / "model.joblib"
    if args.action == "generate":
        write_json(data_path, generate(name))
        print(data_path)
        return
    if args.action == "train":
        data = read_json(data_path)
        artifact = visits.train(data["primary"]) if name == "visits" else replies.train(data)
        artifact["metadata"] = {
            "model_version": VERSIONS[name],
            "trained_on_utc": datetime.now(UTC).date().isoformat(),
            "seed": SEEDS[name],
        }
        joblib.dump(artifact, model_path)
        result = {k: artifact[k] for k in ("metadata", "threshold")}
        fields = ("c", "splits") if name == "visits" else ("training_pairs", "splits", "validation")
        result.update({key: artifact[key] for key in fields})
        write_json(directory / "training.json", result)
    else:
        artifact = joblib.load(model_path)
        metadata = artifact["metadata"]
        if args.action == "predict":
            payload = read_json(args.input)
            output = (
                visits.predict(
                    artifact, payload["visits"], date.fromisoformat(payload["as_of_date"])
                )
                if name == "visits"
                else replies.recommend(artifact, payload)
            )
        else:
            data = read_json(data_path)
            if args.action == "demo":
                output = demo(name, artifact, data)
            elif name == "visits":
                output = {
                    scenario: visits.evaluate(artifact, histories)
                    for scenario, histories in data.items()
                }
            else:
                output = replies.evaluate(artifact, data)
        result = {"metadata": metadata, "result": output}
        if args.action != "predict":
            write_json(directory / f"{args.action}.json", result)
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
