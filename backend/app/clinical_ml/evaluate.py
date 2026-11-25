"""Evaluate a saved 90-day model on a declared, fully observed export window."""

import argparse
import json
from datetime import date
from pathlib import Path

from .model_store import verify
from .selection import dataset, metrics, subset
from .train import read_histories


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    parser.add_argument("artifact", type=Path)
    parser.add_argument("--cutoff", required=True, type=date.fromisoformat)
    parser.add_argument("--observed-until", required=True, type=date.fromisoformat)
    args = parser.parse_args()
    artifact = verify(args.artifact)
    if artifact.get("feature_schema") != 2:
        parser.error("Evaluation requires a model from the current clinical trainer")
    histories, _ = read_histories(args.source)
    try:
        rows = dataset(histories, args.cutoff, args.observed_until)
    except ValueError as error:
        parser.error(str(error))
    if len({label for _, label in rows.values()}) != 2:
        parser.error("Evaluation requires both classes")
    x, y = zip(*rows.values(), strict=True)
    probabilities = artifact["model"].predict_proba(subset(x, artifact["columns"]))[:, 1]
    print(json.dumps({
        "version": artifact["metadata"]["version"],
        "cutoff": args.cutoff.isoformat(),
        "observed_until": args.observed_until.isoformat(),
        "n": len(y),
        "return_rate": sum(y) / len(y),
        **metrics(y, probabilities, probabilities),
    }, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
