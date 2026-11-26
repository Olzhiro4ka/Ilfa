"""Synthetic longitudinal visits and point-in-time evaluation."""

from bisect import bisect_right
from collections import defaultdict
from datetime import date, timedelta
from decimal import Decimal
from math import ceil, cos, pi
from random import Random
from statistics import median

from sklearn.compose import ColumnTransformer
from sklearn.impute import SimpleImputer
from sklearn.linear_model import LogisticRegression
from sklearn.metrics import average_precision_score, brier_score_loss
from sklearn.pipeline import make_pipeline
from sklearn.preprocessing import StandardScaler

START = date(2020, 1, 1)
END = date(2025, 12, 31)
WINDOW = timedelta(days=90)
CUTS = {
    "train": ["2021-01-01", "2021-07-01", "2022-01-01", "2022-07-01", "2023-01-01"],
    "validation": ["2023-05-01", "2023-11-01"],
    "test": ["2024-03-01", "2024-09-01", "2025-05-01"],
}
FEATURES = ("recency_days", "visit_count", "revenue", "median_interval_days")


def generate(seed, shift=False, count=1800):
    rng = Random(seed)
    histories = {}
    for patient in range(count):
        current = START + timedelta(days=rng.randrange(2050))
        cadence = rng.choice([35, 65, 110, 180, 340] if shift else [24, 42, 85, 155, 290])
        dropout = rng.choice([0.025, 0.08, 0.24, 0.7])
        price = rng.choice([1500, 3700, 8200])
        visits = []
        while current <= END:
            visits.append(
                [
                    current.isoformat(),
                    str(Decimal(price + rng.randrange(600)).quantize(Decimal("0.01"))),
                ]
            )
            if rng.random() < dropout:
                break
            seasonal = 1 + (0.36 if shift else 0.22) * cos(
                2 * pi * current.timetuple().tm_yday / 365
            )
            current += timedelta(
                days=max(4, round(cadence * seasonal * rng.lognormvariate(0, 0.37)))
            )
        histories[str(patient)] = visits
    return histories


def snapshot(visits, cutoff, observed_until=None):
    """Omit unknown labels and patients without prior visits; pass None for scoring."""
    if observed_until is not None and cutoff + WINDOW > observed_until:
        return None
    dates = [date.fromisoformat(visit[0]) for visit in visits]
    index = bisect_right(dates, cutoff)
    if index == 0:
        return None
    history = dates[:index]
    gaps = [(right - left).days for left, right in zip(history, history[1:])]
    revenue = sum(Decimal(visit[1]) for visit in visits[:index])
    features = [(cutoff - history[-1]).days, index, float(revenue), median(gaps) if gaps else None]
    label = None
    if observed_until is not None:
        label = int(index < len(dates) and dates[index] <= cutoff + WINDOW)
    return features, label


def rows(histories, cuts, observed_until=END):
    result = []
    for cut in map(date.fromisoformat, cuts):
        for visits in histories.values():
            row = snapshot(visits, cut, observed_until)
            if row is not None:
                result.append(row)
    return tuple(zip(*result, strict=True))


def group(features):
    recency, frequency, revenue, _ = features
    return (
        bisect_right([30, 90, 180], recency),
        min(frequency, 4),
        bisect_right([5000, 20000], revenue),
    )


def train(histories, cuts=CUTS, observed_until=END):
    x, y = rows(histories, cuts["train"], observed_until)
    xv, yv = rows(histories, cuts["validation"], observed_until)
    candidates = []
    for c in (0.01, 0.1, 1.0, 10.0):
        preprocess = ColumnTransformer(
            [
                ("interval", SimpleImputer(strategy="median", add_indicator=True), [3]),
            ],
            remainder="passthrough",
        )
        model = make_pipeline(
            preprocess, StandardScaler(), LogisticRegression(C=c, max_iter=1000, random_state=41)
        )
        model.fit(x, y)
        candidates.append((average_precision_score(yv, model.predict_proba(xv)[:, 1]), c, model))
    _, c, model = max(candidates, key=lambda candidate: candidate[0])
    probabilities = model.predict_proba(xv)[:, 1]
    threshold = sorted(probabilities, reverse=True)[ceil(len(yv) * 0.1) - 1]
    bins = defaultdict(list)
    for features, label in zip(x, y, strict=True):
        bins[group(features)].append(label)
    prior = sum(y) / len(y)
    return {
        "model": model,
        "c": c,
        "threshold": float(threshold),
        "prior": prior,
        "rfm": {
            key: (sum(labels) + 10 * prior) / (len(labels) + 10) for key, labels in bins.items()
        },
        "splits": {"train": describe(y), "validation": describe(yv)},
    }


def describe(labels):
    return {"n": len(labels), "return_rate": round(sum(labels) / len(labels), 6)}


def evaluate(artifact, histories, cuts=CUTS, observed_until=END):
    x, y = rows(histories, cuts["test"], observed_until)
    scores = {
        "recency": [-row[0] for row in x],
        "rfm": [artifact["rfm"].get(group(row), artifact["prior"]) for row in x],
        "logistic": artifact["model"].predict_proba(x)[:, 1],
    }
    result = describe(y)
    for name, values in scores.items():
        top = sorted(range(len(y)), key=lambda i: -values[i])[: ceil(len(y) * 0.1)]
        result[name] = {
            "pr_auc_ap": round(average_precision_score(y, values), 6),
            "precision_at_10_percent": round(sum(y[i] for i in top) / len(top), 6),
        }
        if name != "recency":
            result[name]["brier"] = round(brier_score_loss(y, values), 6)
    selected = [
        label
        for label, score in zip(y, scores["logistic"], strict=True)
        if score >= artifact["threshold"]
    ]
    result["validation_threshold_on_test"] = {
        "coverage": round(len(selected) / len(y), 6),
        "precision": round(sum(selected) / len(selected), 6) if selected else None,
    }
    return result


def predict(artifact, history, cutoff):
    row = snapshot(sorted(history, key=lambda visit: visit[0]), cutoff)
    if row is None:
        return {"reason": "no observed visits"}
    features, _ = row
    probability = float(artifact["model"].predict_proba([features])[0][1])
    return {
        "as_of_date": cutoff.isoformat(),
        "features": dict(zip(FEATURES, features, strict=True)),
        "probability": round(probability, 6),
        "above_validation_threshold": probability >= artifact["threshold"],
    }
