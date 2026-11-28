"""Verify, activate or roll back a trusted local model artifact."""

import argparse
import fcntl
import hashlib
import json
import math
import os
import tempfile
from datetime import UTC, date, datetime
from pathlib import Path
from uuid import UUID, uuid4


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
    import joblib

    artifact = joblib.load(path)
    metadata = artifact["metadata"]
    if not metadata["version"] or not metadata["trained_at"]:
        raise ValueError("Missing version metadata")
    for amount in ("20.00", None):
        if probability(artifact, [["2026-01-01", amount]], date(2026, 2, 1)) is None:
            raise ValueError("Model returned no probability")
    return artifact


def activate(active, candidate):
    from .train import publish

    previous = active.with_name("previous.joblib")
    if candidate.resolve() in (active.resolve(), previous.resolve()):
        raise ValueError("Candidate must be stored separately from active and previous models")
    artifact = {key: value for key, value in verify(candidate).items() if key != "candidates"}
    if active.exists():
        publish(previous, verify(active))
    publish(active, artifact)
    return artifact



def managed_root():
    return Path(os.environ["ILFA_MODEL_STORE"]).resolve(strict=True)


def sha256_file(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def save_version(root, artifact, *, dataset_id, revision, report):
    from .train import publish

    version = uuid4()
    with tempfile.TemporaryDirectory(dir=root, prefix=".training-") as directory:
        staged = Path(directory) / str(version)
        staged.mkdir(mode=0o700)
        publish(staged / "model.joblib", {key: value for key, value in artifact.items() if key != "candidates"})
        metadata = artifact["metadata"]
        parameters = artifact["model"].get_params()
        safe_parameters = {
            key: value for key, value in parameters.items()
            if isinstance(value, (int, float, bool)) or value is None
        }
        manifest = {
            "version": str(version),
            "trained_at": metadata["trained_at"],
            "algorithm": metadata.get("algorithm", "logistic"),
            "feature_schema": artifact.get("feature_schema", 1),
            "columns": list(artifact.get("columns", [])),
            "parameters": safe_parameters,
            "dataset_id": dataset_id,
            "revision": revision,
            "observed_until": metadata.get("observed_until"),
            "cutoffs": metadata.get("cutoffs"),
            "data_quality": metadata.get("data_quality"),
        }
        write_json(staged / "evaluation.json", report)
        manifest["sha256"] = {
            name: sha256_file(staged / name) for name in ("model.joblib", "evaluation.json")
        }
        write_json(staged / "manifest.json", manifest)
        staged.rename(root / str(version))
    return manifest


def write_json(path, value):
    with path.open("x", encoding="utf-8") as stream:
        json.dump(value, stream, ensure_ascii=False, indent=2, allow_nan=False)
        stream.flush()
        os.fsync(stream.fileno())


def managed_file(root, version: UUID, name):
    path = root / str(version) / name
    if path.is_symlink() or path.parent.is_symlink() or not path.is_file():
        raise FileNotFoundError(name)
    return path


def manifest_for(root, version):
    payload = json.loads(managed_file(root, version, "manifest.json").read_text())
    if payload["version"] != str(version):
        raise ValueError("Version metadata mismatch")
    return payload


def verify_version(root, version):
    manifest = manifest_for(root, version)
    for name in ("model.joblib", "evaluation.json"):
        path = managed_file(root, version, name)
        if sha256_file(path) != manifest["sha256"][name]:
            raise ValueError("Model checksum mismatch")
    return verify(managed_file(root, version, "model.joblib"))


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


def train_synthetic(seed):
    from datetime import timedelta

    from .selection import dataset, fit
    from .visits import END, WINDOW, generate

    cuts = [date(2022, 1, 1), date(2023, 1, 1), date(2024, 1, 1)]
    histories = generate(seed)
    holdouts = [dataset(histories, cutoff, END) for cutoff in cuts]
    artifact, scores = fit(holdouts)
    artifact["metadata"] = {
        **scores,
        "version": f"synthetic-{seed}-{uuid4().hex[:12]}",
        "trained_at": datetime.now(UTC).isoformat(),
        "observed_until": (cuts[-1] + WINDOW + timedelta(days=1)).isoformat(),
        "cutoffs": [cutoff.isoformat() for cutoff in cuts],
        "data_quality": {"patient_keys": len(histories)},
    }
    return artifact, {"status": "fresh_period_unavailable", "holdout": scores}


def main():
    from .train import publish

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("verify", "activate", "rollback", "synthetic", "record-synthetic", "import-trusted"))
    parser.add_argument("path", type=Path, nargs="?")
    parser.add_argument("candidate", type=Path, nargs="?")
    parser.add_argument("--algorithm", choices=("logistic", "catboost"), default="logistic",
                        help="Algorithm for the synthetic model")
    parser.add_argument("--seed", type=int, default=4107)
    parser.add_argument("--revision", default=os.environ.get("ILFA_CODE_REVISION"))
    args = parser.parse_args()
    if args.action != "record-synthetic" and args.path is None:
        parser.error("Supply the artifact path")
    if args.action in ("record-synthetic", "import-trusted") and not args.revision:
        parser.error("Supply the training code revision")
    if args.action == "import-trusted":
        artifact = verify(args.path)
        result = save_version(
            managed_root(), artifact, dataset_id=sha256_file(args.path), revision=args.revision,
            report={"status": "fresh_period_unavailable", "source": "trusted_legacy"},
        )
        print(json.dumps(result, ensure_ascii=False))
        return
    if args.action == "record-synthetic":
        artifact, report = train_synthetic(args.seed)
        result = save_version(
            managed_root(), artifact, dataset_id=f"synthetic-{args.seed}", revision=args.revision,
            report=report,
        )
        print(json.dumps(result, ensure_ascii=False))
        return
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
