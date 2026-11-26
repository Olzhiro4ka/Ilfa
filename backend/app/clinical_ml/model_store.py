"""Verify, activate or roll back a trusted local model artifact."""

import argparse
import fcntl
import json
import math
from datetime import UTC, date, datetime
from pathlib import Path

import joblib

from .train import publish


def probability(artifact, history, cutoff):
    if artifact.get("feature_schema") == 2:
        from .selection import features, subset

        vector = features(history, cutoff)
        if vector is None:
            return None
        value = artifact["model"].predict_proba(subset([vector], artifact["columns"]))[0][1]
    else:
        from .visits import predict

        legacy = [[day, amount or "0.00"] for day, amount in history]
        value = predict(artifact, legacy, cutoff).get("probability")
    if value is not None and (not math.isfinite(value) or not 0 <= value <= 1):
        raise ValueError("Invalid model probability")
    return value


def verify(path):
    artifact = joblib.load(path)
    metadata = artifact["metadata"]
    if not metadata["version"] or not metadata["trained_at"]:
        raise ValueError("Missing version metadata")
    for amount in ("20.00", None):
        if probability(artifact, [["2026-01-01", amount]], date(2026, 2, 1)) is None:
            raise ValueError("Model returned no probability")
    return artifact


def activate(active, candidate):
    previous = active.with_name("previous.joblib")
    if candidate.resolve() in (active.resolve(), previous.resolve()):
        raise ValueError("Candidate must be stored separately from active and previous models")
    artifact = {key: value for key, value in verify(candidate).items() if key != "candidates"}
    if active.exists():
        publish(previous, verify(active))
    publish(active, artifact)
    return artifact


def synthetic_catboost():
    from catboost import CatBoostClassifier

    from .selection import NON_MONETARY, SEED, dataset, subset
    from .visits import END, generate

    examples = dataset(generate(4107), date(2023, 1, 1), END)
    features, labels = zip(*examples.values(), strict=True)
    model = CatBoostClassifier(
        depth=4, learning_rate=0.05, l2_leaf_reg=7, iterations=60,
        random_seed=SEED, thread_count=2, verbose=False, allow_writing_files=False,
    )
    model.fit(subset(features, NON_MONETARY), list(labels))
    return {"model": model, "feature_schema": 2, "columns": NON_MONETARY}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("verify", "activate", "rollback", "synthetic"))
    parser.add_argument("path", type=Path)
    parser.add_argument("candidate", type=Path, nargs="?")
    parser.add_argument("--algorithm", choices=("logistic", "catboost"), default="logistic",
                        help="Algorithm for the synthetic model")
    args = parser.parse_args()
    if args.action == "synthetic":
        from .visits import generate, train

        artifact = synthetic_catboost() if args.algorithm == "catboost" else train(generate(4107))
        artifact["metadata"] = {
            "version": f"synthetic-{args.algorithm}-1",
            "algorithm": args.algorithm,
            "trained_at": datetime.now(UTC).isoformat(),
        }
        publish(args.path, artifact)
    elif args.action == "verify":
        artifact = verify(args.path)
    else:
        args.path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        with args.path.with_name(".switch.lock").open("a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            if args.action == "activate":
                if args.candidate is None:
                    parser.error("Activation requires a candidate path")
                artifact = activate(args.path, args.candidate)
            else:
                artifact = verify(args.path.with_name("previous.joblib"))
                publish(args.path, artifact)
    print(json.dumps(artifact["metadata"], ensure_ascii=False))


if __name__ == "__main__":
    main()
