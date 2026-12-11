"""Generate offline logs, freeze detector pipelines and evaluate them once."""
import argparse
from collections import Counter
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from pathlib import Path
from random import Random

import joblib
from sklearn.ensemble import GradientBoostingClassifier
from sklearn.linear_model import LogisticRegression
from sklearn.metrics import confusion_matrix
from sklearn.pipeline import Pipeline
from sklearn.preprocessing import StandardScaler

from ..replay import DEFAULT_THRESHOLD, run_catalog
from .data import digest, file_digest, inspect_run, prepare, read_json, write_json
from .experiment import (
    REQUEST_COUNT, UNIQUE_IPS, baseline_predictions, choose_threshold, cohort,
    current_schema, detector_metrics, ratio, versions,
)
from .offline_experiment import BOOSTING_OPTIONS, probabilities
from .offline_fixture import DEVELOPMENT, HOLDOUT, scenario
from .simulate import write_fixture


BUNDLE = "floodwatch_detector_bundle_v1"
REPORT = "floodwatch_detector_comparison_v1"
ALLOCATION = {
    "train": DEVELOPMENT * 5,
    "validation": DEVELOPMENT * 2,
    "test": DEVELOPMENT * 2 + HOLDOUT * 4,
}


def generate(root, seed):
    root.mkdir()
    random = Random(seed)
    manifest = []
    first = datetime(2026, 1, 1, tzinfo=timezone.utc)
    for part, families in ALLOCATION.items():
        for family in families:
            index = len(manifest)
            run_seed = random.getrandbits(64)
            run_id = f"detector-{seed}-{index + 1:02}"
            run_random = Random(run_seed)
            slots, label_gaps, reader_gaps = scenario(family, run_random, index)
            # Vary deployment-wide traits independently of the labelled traffic.
            intensity = run_random.uniform(0.65, 1.65)
            latency = run_random.uniform(0.70, 1.45)
            path_shift = run_random.uniform(-0.25, 0.25)
            adjusted = [
                replace(slot, requests=max(1, round(slot.requests * intensity)) if slot.requests else 0,
                        path_bias=min(1., max(0., slot.path_bias + path_shift)),
                        latency=slot.latency * latency)
                for slot in slots
            ]
            write_fixture(root / "runs" / run_id, run_id, first + timedelta(days=index), run_random,
                          scenario=adjusted, family=family, label_gaps=label_gaps, reader_gaps=reader_gaps)
            manifest.append({"run_id": run_id, "group": run_id, "split": part, "family": family, "seed": run_seed})
    write_json(root / "manifest.json", {"seed": seed, "provenance": "synthetic_test", "runs": manifest})
    write_json(root / "split.json", {"runs": [
        {field: item[field] for field in ("run_id", "group", "split")} for item in manifest
    ]})


def selection(rows, scores):
    labels = [row["detector_y"] for row in rows]
    cutoff = choose_threshold(labels, scores)
    _, fp, _, tp = confusion_matrix(labels, [score >= cutoff for score in scores], labels=[0, 1]).ravel()
    positives = sum(labels)
    return {"cutoff": cutoff, "precision": float(tp / (tp + fp)),
            "f1": float(2 * tp / (positives + tp + fp))}


def fit(root, bundle):
    bundle.mkdir()
    dataset = prepare(root / "runs", root / "split.json", synthetic=True)
    write_json(bundle / "dataset.json", dataset)
    train, validation = [
        cohort([row for row in dataset["rows"] if row["split"] == part], "detector")
        for part in ("train", "validation")
    ]
    configs = {
        "logistic": [{"C": c, "max_iter": 1000, "random_state": 0} for c in (0.1, 1.0, 10.0)],
        "boosting": [{**BOOSTING_OPTIONS, "max_depth": depth} for depth in (1, 2, 3)],
    }
    models, results = {}, {}
    for method, options in configs.items():
        candidates = []
        for config in options:
            steps = ([("scale", StandardScaler()), ("model", LogisticRegression(**config))]
                     if method == "logistic" else [("model", GradientBoostingClassifier(**config))])
            model = Pipeline(steps).fit([row["detector_x"] for row in train], [row["detector_y"] for row in train])
            metrics = selection(validation, probabilities(validation, model, "detector_x"))
            candidates.append((model, {**metrics, "settings": config}))
        models[method], winner = max(candidates, key=lambda item: (
            item[1]["f1"], item[1]["precision"],
        ))
        results[method] = {**winner, "validation_candidates": [metrics for _, metrics in candidates]}
    selected = max(results, key=lambda method: (results[method]["f1"], results[method]["precision"]))
    joblib.dump(models, bundle / "pipeline.joblib", compress=3)
    metadata = {
        "schema": BUNDLE, "provenance": "synthetic_test", "selected": selected, "models": results,
        "features": current_schema()["detector"], "versions": versions(),
        "pipeline_sha256": file_digest(bundle / "pipeline.joblib"),
        "dataset_sha256": file_digest(bundle / "dataset.json"),
        "split_sha256": file_digest(root / "split.json"),
        "manifest_sha256": file_digest(root / "manifest.json"),
        "selection_rule": "Validation F1, then precision, then grid order. Family tie favors logistic.",
        "train_runs": sorted({row["run_id"] for row in train}),
        "validation_runs": sorted({row["run_id"] for row in validation}),
    }
    write_json(bundle / "frozen.json", {**metadata, "version": digest(metadata)})


def decisions(rows, models, cutoffs):
    outcomes = {"threshold": baseline_predictions(rows, DEFAULT_THRESHOLD)}
    scores = {}
    for method, model in models.items():
        score = probabilities(rows, model, "detector_x")
        outcomes[method] = ["alert" if value >= cutoffs[method] else "normal" for value in score]
        scores[method] = score
    return outcomes, scores


def summarize(rows, outcomes, episodes):
    metrics = {}
    for name, result in outcomes.items():
        stats = detector_metrics(rows, result, episodes)
        tn, fp, fn, tp = map(int, confusion_matrix(
            [row["detector_y"] for row in rows], [value == "alert" for value in result], labels=[0, 1]
        ).ravel())
        metrics[name] = {
            **stats, "counts": {"tn": tn, "fp": fp, "fn": fn, "tp": tp},
            "f1": ratio(2 * tp, 2 * tp + fp + fn) if tp + fn else None,
            "false_windows_by_traffic": dict(Counter(
                row["traffic"] for row, decision in zip(rows, result, strict=True)
                if decision == "alert" and row["detector_y"] == 0
            )),
        }
    return metrics


def overlap(rows):
    by_class = {}
    for traffic in ("background", "legitimate_surge", "http_flood"):
        pool = [row["detector_x"] for row in rows if row["traffic"] == traffic]
        by_class[traffic] = {
            "request_range": [min(item[REQUEST_COUNT] for item in pool), max(item[REQUEST_COUNT] for item in pool)],
            "ips_range": [min(item[UNIQUE_IPS] for item in pool), max(item[UNIQUE_IPS] for item in pool)],
        }
    paired = Counter((row["detector_x"][REQUEST_COUNT], row["detector_x"][UNIQUE_IPS], row["traffic"]) for row in rows)
    flood = {(count, ips) for count, ips, traffic in paired if traffic == "http_flood"}
    surge = {(count, ips) for count, ips, traffic in paired if traffic == "legitimate_surge"}
    return {"ranges": by_class, "shared_flood_surge_count_ip_pairs": len(flood & surge)}


def real_normal(roots):
    rows, coverage, included = [], Counter(), {}
    seen = set()
    for root in roots:
        catalog = run_catalog(root)
        for run in catalog.values():
            if run.origin != "local_nginx" or run.run_id in included:
                continue
            inventory, windows, episodes = inspect_run(run)
            known = {row["detector_y"] for row in windows} - {None}
            if episodes or known != {0} or not inventory["client_log_verified"] or not inventory["detector_comparable"]:
                continue
            fingerprint = inventory["observation_copy_sha256"]
            if fingerprint in seen:
                raise ValueError(f"Дубликат реальной записи: {run.run_id}")
            seen.add(fingerprint)
            included[run.run_id] = {"windows": inventory["windows"], "input_sha256": inventory["input_sha256"]}
            coverage.update(inventory["coverage"])
            rows.extend(cohort(windows, "detector"))
    if not rows:
        raise ValueError("Нет проверенных размеченных реальных записей нормы")
    return rows, included, coverage


def load_bound(path, filename, field, metadata):
    value = path / filename
    if file_digest(value) != metadata[field]:
        raise ValueError(f"Контрольная сумма изменилась: {value}")
    return value


def evaluate(root, bundle, previous, real_roots):
    frozen_path = bundle / "frozen.json"
    frozen = read_json(frozen_path)
    assert frozen["schema"] == BUNDLE and frozen["version"] == digest({
        name: value for name, value in frozen.items() if name != "version"
    })
    for name in ("split", "manifest"):
        load_bound(root, f"{name}.json", f"{name}_sha256", frozen)
    dataset = read_json(load_bound(bundle, "dataset.json", "dataset_sha256", frozen))
    models = joblib.load(load_bound(bundle, "pipeline.joblib", "pipeline_sha256", frozen))
    old = read_json(previous / "frozen.json")
    assert old["provenance"] == "synthetic_test" and old["features"] == current_schema()["detector"]
    old_models = joblib.load(load_bound(previous, "pipeline.joblib", "pipeline_sha256", old))
    models.update({f"old_{name}": model for name, model in old_models.items()})
    cutoffs = {name: value["cutoff"] for name, value in frozen["models"].items()}
    cutoffs.update({f"old_{name}": value["selected"]["cutoff"] for name, value in old["selection"].items()})
    parts = {}
    test, episodes = [], []
    manifest = read_json(root / "manifest.json")
    membership = {item["run_id"]: item for item in manifest["runs"]}
    for part in ALLOCATION:
        windows = [row for row in dataset["rows"] if row["split"] == part]
        rows = cohort(windows, "detector")
        part_episodes = [episode for episode in dataset["episodes"] if episode["split"] == part]
        ids = sorted({row["run_id"] for row in windows})
        parts[part] = {
            "runs": len(ids), "run_ids": ids, "windows": len(windows), "comparable_windows": len(rows),
            "positive_episodes": len(part_episodes), "coverage": dict(Counter(row["coverage"] for row in windows)),
            "traffic_windows": dict(Counter(row["traffic"] for row in rows)),
            "normal_hours": sum(row["detector_y"] == 0 for row in rows) * 5 / 3600,
        }
        if part == "test":
            test, episodes = rows, part_episodes
    assert not set(parts["test"]["run_ids"]).intersection(frozen["train_runs"] + frozen["validation_runs"])
    recorded, recorded_runs, recording_coverage = real_normal(real_roots)
    held_run_ids = {row["run_id"] for row in test if membership[row["run_id"]]["family"] in HOLDOUT}
    with (bundle / "test-started.txt").open("x", encoding="utf-8") as file:
        file.write(file_digest(frozen_path) + "\n")

    outcomes, scores = decisions(test, models, cutoffs)
    normal_outcomes, normal_scores = decisions(recorded, models, cutoffs)
    evidence = {}
    for name, rows, resolved, probabilities_by_model in (
        ("synthetic", test, outcomes, scores), ("real_normal", recorded, normal_outcomes, normal_scores),
    ):
        evidence[name] = [{
            "run_id": row["run_id"], "window_start": row["window_start"], "window_end": row["window_end"],
            "decision_at": row["decision_at"], "server_id": row["server_id"],
            "request_count": row["detector_x"][REQUEST_COUNT], "label": row["detector_y"],
            "traffic": row["traffic"], "decisions": {method: values[index] for method, values in resolved.items()},
            "scores": {method: values[index] for method, values in probabilities_by_model.items()},
        } for index, row in enumerate(rows)]
    write_json(bundle / "predictions.json", evidence)
    indices = [index for index, row in enumerate(test) if row["run_id"] in held_run_ids]
    held_metrics = summarize([test[index] for index in indices],
                             {name: [values[index] for index in indices] for name, values in outcomes.items()},
                             [episode for episode in episodes if episode["run_id"] in held_run_ids])
    known_norm = summarize(recorded, normal_outcomes, [])
    example = next((row for row in evidence["real_normal"]
                    if row["traffic"] == "legitimate_surge" and row["decisions"]["threshold"] == "alert"), None)
    reason = "Пригодный независимый архив реального HTTP Flood с отметками эпизодов и доступности строк не подтверждён."
    write_json(bundle / "report.json", {
        "schema": REPORT, "model_version": frozen["version"], "selected": frozen["selected"],
        "frozen_sha256": file_digest(frozen_path), "previous_frozen_sha256": file_digest(previous / "frozen.json"),
        "predictions_sha256": file_digest(bundle / "predictions.json"), "partitions": parts,
        "cohorts": {
            "synthetic": {"status": "evaluated", "reason": "Проверка на синтетических журналах генератора.",
                          "metrics": summarize(test, outcomes, episodes), "class_overlap": overlap(test),
                          "holdout_families": list(HOLDOUT), "holdout_metrics": held_metrics},
            "real_normal": {"status": "evaluated", "reason": "Ранее наблюдавшиеся нормальные записи отдельного пересчёта; три пилота связаны.",
                            "metrics": known_norm, "runs": recorded_runs, "coverage": dict(recording_coverage)},
            "real_flood": {"status": "unavailable", "reason": reason, "metrics": None},
        },
        "example": example,
        "admission": {"status": "comparison", "reason": reason, "real_test_verified": False,
                      "independent_positive_groups": 0,
                      "normal_hours": known_norm[frozen["selected"]]["normal_exposure_source_hours"],
                      "long_episode_count": 0, "detected_in_10": 0,
                      "false_series": known_norm[frozen["selected"]]["false_alert_episodes"]},
    })


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("step", choices=("simulate", "fit", "test"))
    parser.add_argument("root", type=Path)
    parser.add_argument("--seed", type=int, default=2026120902)
    parser.add_argument("--bundle", type=Path)
    parser.add_argument("--previous", type=Path)
    parser.add_argument("--real", type=Path, action="append", default=[])
    args = parser.parse_args()
    if args.step == "simulate":
        generate(args.root, args.seed)
    elif args.bundle is None:
        parser.error("--bundle is required")
    elif args.step == "fit":
        fit(args.root, args.bundle)
    elif args.previous is None or not args.real:
        parser.error("--previous and --real are required for test")
    else:
        evaluate(args.root, args.bundle, args.previous, args.real)


if __name__ == "__main__":
    main()
