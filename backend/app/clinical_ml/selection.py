"""Point-in-time probability and ranking comparison for the clinic export."""

from bisect import bisect_right
from collections import defaultdict
from datetime import date
from decimal import Decimal
from math import ceil
from statistics import median, pstdev
from time import perf_counter

from catboost import CatBoostClassifier
from sklearn.impute import SimpleImputer
from sklearn.linear_model import LogisticRegression
from sklearn.metrics import average_precision_score, brier_score_loss
from sklearn.pipeline import make_pipeline
from sklearn.preprocessing import StandardScaler

from .visits import WINDOW, group

SEED = 41
BUDGET = ((3, 0.03, 3), (4, 0.05, 7), (5, 0.08, 12))
FEATURES = (
    "recency_days", "visit_count", "known_charges", "median_interval_days",
    "visits_30d", "visits_90d", "visits_180d", "interval_std_days", "unknown_revenue_share",
)
NON_MONETARY = (0, 1, 3, 4, 5, 6, 7)


def features(history, cutoff):
    prior = [(date.fromisoformat(day), amount) for day, amount in history
             if day <= cutoff.isoformat()]
    if not prior:
        return None
    ages = [(cutoff - day).days for day, _ in prior]
    gaps = [left - right for left, right in zip(ages, ages[1:])]
    amounts = [Decimal(amount) for _, amount in prior if amount is not None]
    return [
        ages[-1], len(prior), float(sum(amounts)), median(gaps) if gaps else float("nan"),
        *(sum(age < days for age in ages) for days in (30, 90, 180)),
        pstdev(gaps) if len(gaps) >= 2 else float("nan"),
        (len(prior) - len(amounts)) / len(prior),
    ]


def dataset(histories, cutoff, end):
    if cutoff + WINDOW > end:
        raise ValueError("Incomplete label window")
    return {
        key: (vector, int(any(cutoff.isoformat() < day <= (cutoff + WINDOW).isoformat()
                              for day, _ in history)))
        for key, history in histories.items() if (vector := features(history, cutoff)) is not None
    }


def subset(x, columns):
    return [[row[index] for index in columns] for row in x]


def metrics(y, scores, probabilities=None):
    size = ceil(len(y) / 10)
    boundary = sorted(scores, reverse=True)[size - 1]
    above = [label for label, score in zip(y, scores, strict=True) if score > boundary]
    tied = [label for label, score in zip(y, scores, strict=True) if score == boundary]
    precision = (sum(above) + (size - len(above)) * sum(tied) / len(tied)) / size
    result = {
        "pr_auc_ap": round(float(average_precision_score(y, scores)), 6),
        "precision_at_10_percent": round(precision, 6),
    }
    if probabilities is not None:
        result["brier"] = round(float(brier_score_loss(y, probabilities)), 6)
        bins = defaultdict(list)
        for label, score in zip(y, probabilities, strict=True):
            bins[min(int(score * 5), 4)].append((label, float(score)))
        result["calibration"] = [
            {"lower": index / 5, "n": len(values),
             "predicted": round(sum(score for _, score in values) / len(values), 6),
             "observed": round(sum(label for label, _ in values) / len(values), 6)}
            for index, values in sorted(bins.items())
        ]
    return result


def fit(datasets):
    if any(len({row[1] for row in data.values()}) != 2 for data in datasets):
        raise ValueError("Each period requires both classes")
    (x, y), (xv, yv), (xt, yt) = (
        tuple(zip(*data.values(), strict=True))
        for data in datasets
    )
    start = perf_counter()
    baseline = defaultdict(list)
    recency_buckets = defaultdict(list)
    for vector, label in zip(x, y, strict=True):
        baseline[group(vector[:4])].append(label)
        recency_buckets[group(vector[:4])[0]].append(label)
    prior = sum(y) / len(y)
    rfm = {key: (sum(values) + 10 * prior) / (len(values) + 10)
           for key, values in baseline.items()}

    recency_rates = {key: (sum(values) + 10 * prior) / (len(values) + 10)
                     for key, values in recency_buckets.items()}

    def baseline_scores(rows):
        return {
            "recency": [-row[0] for row in rows],
            "rfm": [rfm.get(group(row[:4]), prior) for row in rows],
        }

    winners = {}
    parameters = {}
    for columns, suffix in ((tuple(range(len(FEATURES))), ""), (NON_MONETARY, "_without_money")):
        train_x, valid_x = subset(x, columns), subset(xv, columns)
        for name, configs in (("logistic", (0.01, 0.1, 1.0, 10.0)), ("catboost", BUDGET)):
            budget_results = []
            for config in configs:
                if name == "logistic":
                    model = make_pipeline(
                        SimpleImputer(add_indicator=True, keep_empty_features=True),
                        StandardScaler(), LogisticRegression(C=config, random_state=SEED),
                    )
                    model.fit(train_x, y)
                else:
                    depth, rate, l2 = config
                    model = CatBoostClassifier(
                        depth=depth, learning_rate=rate, l2_leaf_reg=l2, iterations=500,
                        random_seed=SEED, task_type="CPU", thread_count=2, verbose=False,
                        allow_writing_files=False, eval_metric="BrierScore",
                    )
                    model.fit(train_x, list(y), eval_set=(valid_x, list(yv)), early_stopping_rounds=40)
                score = brier_score_loss(yv, model.predict_proba(valid_x)[:, 1])
                budget_results.append((score, config, getattr(model, "tree_count_", None)))
            _, config, trees = min(budget_results)
            key = name + suffix
            parameters[key] = {"config": config, "iterations": trees}
            winners[key] = columns
    search_seconds = perf_counter() - start
    start = perf_counter()
    fitted = {}
    for key, columns in winners.items():
        config = parameters[key]["config"]
        if key.startswith("logistic"):
            model = make_pipeline(
                SimpleImputer(add_indicator=True, keep_empty_features=True),
                StandardScaler(), LogisticRegression(C=config, random_state=SEED),
            )
        else:
            depth, rate, l2 = config
            model = CatBoostClassifier(
                depth=depth, learning_rate=rate, l2_leaf_reg=l2,
                iterations=parameters[key]["iterations"], random_seed=SEED, task_type="CPU",
                thread_count=2, verbose=False, allow_writing_files=False,
            )
        model.fit(subset(x, columns), list(y))
        fitted[key] = model
    fit_seconds = perf_counter() - start

    def evaluate(rows, labels):
        scores = baseline_scores(rows)
        scores.update({key: model.predict_proba(subset(rows, winners[key]))[:, 1]
                       for key, model in fitted.items()})
        probabilities = {
            **scores,
            "recency": [recency_rates.get(bisect_right([30, 90, 180], row[0]), prior)
                        for row in rows],
        }
        return {"n": len(labels), "return_rate": sum(labels) / len(labels),
                "methods": {key: metrics(labels, values, probabilities[key])
                            for key, values in scores.items()}}

    validation = evaluate(xv, yv)
    methods = validation["methods"]
    selected = min(fitted, key=lambda key: methods[key]["brier"])
    ranked = max(methods, key=lambda key: methods[key]["precision_at_10_percent"])
    metadata = {
        "algorithm": selected, "ranking_validation_winner": ranked, "parameters": parameters,
        "train": {"n": len(y), "return_rate": sum(y) / len(y)},
        "validation": validation, "retrospective": evaluate(xt, yt),
        "search_seconds": search_seconds, "fit_seconds": fit_seconds,
    }
    return {
        "model": fitted[selected], "feature_schema": 2, "columns": winners[selected],
        "candidates": {key: {"model": model, "columns": winners[key]}
                       for key, model in fitted.items()},
    }, metadata
