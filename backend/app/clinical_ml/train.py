"""Train from an explicitly selected local export and publish a private artifact."""

import argparse
import hashlib
import json
import os
import re
import tempfile
from collections import Counter, defaultdict
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from time import perf_counter
from uuid import uuid4

import joblib

from app.clinical_ml import selection, visits
from app.ingestion.xls import InvalidCard, parse_card

CUTS = tuple(map(date.fromisoformat, ("2026-01-01", "2026-04-02", "2026-07-02")))


def read_histories(directory, *, comparison=False, fingerprints=None):
    counters = Counter()
    by_number = defaultdict(list)
    seen = set()
    paths = sorted(path for path in directory.rglob("*")
                   if path.is_file() and path.suffix.lower() == ".xls")
    for path in paths:
        content = path.read_bytes()
        digest = hashlib.sha256(content).digest()
        if fingerprints is not None:
            fingerprints.append(digest)
        if digest in seen:
            counters["exact_duplicates"] += 1
            continue
        stem = path.stem
        filename_number = str(int(stem)) if re.fullmatch(r"[0-9]{1,14}", stem) else None
        try:
            card = parse_card(content, filename_number)
        except InvalidCard as error:
            counters[error.code] += 1
            if error.code != "XLS_VISIT_NUMBER_MISMATCH":
                seen.add(digest)
            continue
        seen.add(digest)
        if not card.services:
            counters["empty_service_tables"] += 1
        else:
            counters["with_services"] += 1
        record = (card.patient_key, card.visit_date.isoformat(),
                  str(card.revenue) if card.services else None, (card.sex or "").casefold())
        by_number[card.number].append(record)

    def assemble(include_empty):
        histories = defaultdict(list)
        sex = defaultdict(set)
        records = []
        conflicts = 0
        for competing in by_number.values():
            eligible = [row for row in competing if include_empty or row[2] is not None]
            if len(eligible) > 1:
                conflicts += 1
            elif eligible:
                patient, day, revenue, sex_value = eligible[0]
                records.append((patient, day, revenue))
                if sex_value:
                    sex[patient].add(sex_value)
        for patient, day, revenue in records:
            if len(sex[patient]) <= 1:
                histories[patient].append([day, revenue])
        for history in histories.values():
            history.sort(key=lambda row: row[0])
        return histories, {
            "conflicting_visit_numbers": conflicts,
            "conflicting_patient_keys": sum(len(values) > 1 for values in sex.values()),
            "visits": sum(map(len, histories.values())),
            "patient_keys": len(histories),
            "unknown_revenue": sum(amount is None for h in histories.values() for _, amount in h),
        }

    histories, after = assemble(True)
    if comparison:
        before, before_counts = assemble(False)
        return histories, {**counters, **after}, before, before_counts
    return histories, {**counters, **after}


def prepare_cuts(first, end):
    test = end - visits.WINDOW
    validation = test - visits.WINDOW - timedelta(days=1)
    train = validation - visits.WINDOW - timedelta(days=1)
    if train - first < timedelta(days=60):
        raise ValueError(
            "For three complete windows, at least 60 days of initial history are required."
        )
    return {
        name: [day.isoformat()]
        for name, day in (("train", train), ("validation", validation), ("test", test))
    }


def publish(path, artifact):
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    fd, temporary = tempfile.mkstemp(dir=path.parent)
    try:
        with os.fdopen(fd, "wb") as stream:
            joblib.dump(artifact, stream)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
    finally:
        Path(temporary).unlink(missing_ok=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    parser.add_argument("artifact", type=Path, nargs="?")
    parser.add_argument("--revision", default=os.environ.get("ILFA_CODE_REVISION"))
    parser.add_argument("--observed-until", required=True, type=date.fromisoformat)
    parser.add_argument("--cutoffs", nargs=3, type=date.fromisoformat, default=CUTS,
                        metavar=("TRAIN", "VALIDATION", "EVALUATION"))
    args = parser.parse_args()
    if os.environ.get("ILFA_MODEL_STORE") and args.artifact is not None:
        parser.error("Omit the artifact path to record a managed version")
    if args.artifact is None and not args.revision:
        parser.error("Supply the training code revision for managed storage")
    if args.artifact is not None and args.artifact.name in ("model.joblib", "previous.joblib"):
        parser.error("Train to a separate candidate artifact")
    start = perf_counter()
    fingerprints = []
    histories, counts, before, before_counts = read_histories(
        args.source, comparison=True, fingerprints=fingerprints,
    )
    read_seconds = perf_counter() - start
    if not histories:
        parser.error("No valid visits in export")
    first = min(history[0][0] for history in histories.values())
    last = max(history[-1][0] for history in histories.values())
    if date.fromisoformat(last) > args.observed_until:
        parser.error("Accepted visits extend beyond the declared observation boundary")
    start = perf_counter()
    cuts = args.cutoffs
    if any(left + visits.WINDOW >= right for left, right in zip(cuts, cuts[1:])):
        parser.error("Previous label window overlaps the next cutoff")
    comparisons = {}
    datasets = []
    for cutoff in cuts:
        old = selection.dataset(before, cutoff, args.observed_until)
        new = selection.dataset(histories, cutoff, args.observed_until)
        shared = old.keys() & new.keys()
        comparisons[cutoff.isoformat()] = {
            "shared": len(shared),
            "zero_to_one": sum(old[key][1] < new[key][1] for key in shared),
            "one_to_zero": sum(old[key][1] > new[key][1] for key in shared),
            "new": len(new.keys() - old.keys()),
            "new_positive": sum(new[key][1] for key in new.keys() - old.keys()),
            "removed": len(old.keys() - new.keys()),
        }
        datasets.append(new)
    feature_seconds = perf_counter() - start
    artifact, evaluation = selection.fit(datasets)
    artifact["metadata"] = {
        **evaluation,
        "version": f"clinic-visits-{uuid4().hex[:12]}",
        "trained_at": datetime.now(UTC).isoformat(),
        "observed_until": args.observed_until.isoformat(),
        "last_visit_date": last,
        "first_visit_date": first,
        "cutoffs": [cut.isoformat() for cut in cuts],
        "patient_overlap": {
            "train_validation": len(datasets[0].keys() & datasets[1].keys()),
            "validation_evaluation": len(datasets[1].keys() & datasets[2].keys()),
        },
        "data_quality": counts,
        "before": before_counts,
        "label_comparison": comparisons,
        "read_seconds": read_seconds,
        "feature_seconds": feature_seconds,
    }
    if args.artifact is None:
        from .model_store import managed_root, save_version

        manifest = save_version(
            managed_root(), artifact,
            dataset_id=hashlib.sha256(b"".join(sorted(fingerprints))).hexdigest(),
            revision=args.revision,
            report={"status": "fresh_period_unavailable", "holdout": evaluation},
        )
        print(json.dumps(manifest, ensure_ascii=False, indent=2))
        return
    publish(args.artifact, artifact)
    print(json.dumps(artifact["metadata"], ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
