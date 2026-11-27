"""Evaluate a saved 90-day model on a declared, fully observed export window."""

import argparse
import json
import os
from datetime import date
from pathlib import Path
from uuid import UUID, uuid4

from .model_store import managed_root, verify, verify_version, write_json
from .selection import dataset, metrics, subset
from .train import read_histories
from .visits import WINDOW, generate


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    parser.add_argument("artifact", help="Managed version UUID or a trusted local legacy artifact")
    parser.add_argument("--cutoff", required=True, type=date.fromisoformat)
    parser.add_argument("--observed-until", required=True, type=date.fromisoformat)
    parser.add_argument("--output", type=Path)
    parser.add_argument("--synthetic-seed", type=int)
    parser.add_argument("--compare-version", type=UUID)
    args = parser.parse_args()
    version = None
    try:
        version = UUID(args.artifact)
    except ValueError:
        if os.environ.get("ILFA_MODEL_STORE"):
            parser.error("Specify a managed version UUID")
        artifact = verify(Path(args.artifact))
    else:
        artifact = verify_version(managed_root(), version)

    report = {"version": artifact["metadata"]["version"], "cutoff": args.cutoff.isoformat(),
              "observed_until": args.observed_until.isoformat()}
    metadata = artifact["metadata"]
    last_cut = max(map(date.fromisoformat, metadata.get("cutoffs", [])), default=None)
    if args.cutoff + WINDOW > args.observed_until or (last_cut and last_cut + WINDOW >= args.cutoff):
        report["status"] = "fresh_period_unavailable"
    else:
        if args.synthetic_seed is None:
            histories, _ = read_histories(args.source)
        else:
            histories = generate(args.synthetic_seed)
        rows = dataset(histories, args.cutoff, args.observed_until)
        if len({label for _, label in rows.values()}) != 2 or not last_cut:
            report["status"] = "fresh_period_unavailable"
        else:
            x, y = zip(*rows.values(), strict=True)
            rates = metadata["train"]["return_rate"]
            report.update(status="evaluated", n=len(y), return_rate=sum(y) / len(y), methods={
                "baseline": metrics(y, [-row[0] for row in x], [rates] * len(y)),
            })
            models = {"candidate": artifact}
            if args.compare_version is not None:
                current = verify_version(managed_root(), args.compare_version)
                current_cuts = current["metadata"].get("cutoffs", [])
                if current.get("feature_schema") != 2 or not current_cuts or (
                    max(map(date.fromisoformat, current_cuts)) + WINDOW >= args.cutoff
                ):
                    parser.error("Current model has no verifiable disjoint evaluation window")
                models["current"] = current
            for name, model in models.items():
                probabilities = model["model"].predict_proba(subset(x, model["columns"]))[:, 1]
                report["methods"][name] = metrics(y, probabilities, probabilities)
    if version is not None:
        directory = managed_root() / "evaluations" / str(version)
        directory.mkdir(mode=0o700, parents=True, exist_ok=True)
        pending = directory / f".{uuid4()}.pending"
        write_json(pending, report)
        pending.rename(directory / f"{uuid4()}.json")
    if args.output:
        write_json(args.output, report)
    elif version is None:
        parser.error("Supply --output for an unmanaged artifact")
    print(json.dumps(report, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
