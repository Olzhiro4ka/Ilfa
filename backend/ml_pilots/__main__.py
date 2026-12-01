"""Run the pilots from the backend directory with uv run --group ml."""

import argparse
import json
from datetime import UTC, date, datetime
from pathlib import Path

import joblib

from app.clinical_ml import visits

ARTIFACTS = Path(__file__).resolve().parents[2] / ".ml-pilots"
SEEDS = {"visits": 4107, "shift": 4108}
VERSIONS = {"visits": "visits-logistic-v1"}


def read_json(path):
    return json.loads(path.read_text(encoding="utf-8"))


def write_json(path, payload):
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def generate(name):
    return {
        "primary": visits.generate(SEEDS[name]),
        "shift": visits.generate(SEEDS["shift"], shift=True),
    }


def demo(artifact):
    fresh = visits.generate(4199, shift=True, count=8)
    cutoff = date(2025, 11, 1)
    return [
        visits.predict(artifact, history, cutoff)
        for history in fresh.values()
        if visits.snapshot(history, cutoff)
    ][:4]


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
        artifact = visits.train(data["primary"])
        artifact["metadata"] = {
            "model_version": VERSIONS[name],
            "trained_on_utc": datetime.now(UTC).date().isoformat(),
            "seed": SEEDS[name],
        }
        joblib.dump(artifact, model_path)
        result = {k: artifact[k] for k in ("metadata", "threshold")}
        fields = ("c", "splits")
        result.update({key: artifact[key] for key in fields})
        write_json(directory / "training.json", result)
    else:
        artifact = joblib.load(model_path)
        metadata = artifact["metadata"]
        if args.action == "predict":
            payload = read_json(args.input)
            output = visits.predict(
                artifact, payload["visits"], date.fromisoformat(payload["as_of_date"])
            )
        elif args.action == "demo":
            output = demo(artifact)
        else:
            output = {
                scenario: visits.evaluate(artifact, histories)
                for scenario, histories in read_json(data_path).items()
            }
        result = {"metadata": metadata, "result": output}
        if args.action != "predict":
            write_json(directory / f"{args.action}.json", result)
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
