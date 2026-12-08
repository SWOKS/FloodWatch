"""Fit on development partitions and evaluate a frozen artifact."""

from collections import Counter, defaultdict
import itertools
from math import isfinite
from pathlib import Path
import platform

import joblib
import numpy
import scipy
import sklearn
from sklearn.linear_model import LogisticRegression
from sklearn.metrics import average_precision_score
from sklearn.pipeline import Pipeline
from sklearn.preprocessing import StandardScaler

from ..replay import DEFAULT_THRESHOLD, baseline_decision, positive_threshold
from .data import MISSING_EVIDENCE, PARTITIONS, SCHEMA, digest, file_digest, read_json, write_json
from .inputs import FEATURE_NAMES, FEATURE_SCHEMA, FORECAST_FEATURES, horizon, utc


ARTIFACT = "floodwatch_analytics_model_v2"
EVALUATION_SCHEMA = "floodwatch_analytics_evaluation_v2"
REQUEST_COUNT = FEATURE_NAMES.index("request_count")
UNIQUE_IPS = FEATURE_NAMES.index("unique_ips")
SETTINGS = {
    "classifier": "LogisticRegression",
    "scaling": "StandardScaler",
    "C": 1.0,
    "max_iter": 1000,
    "random_state": 0,
    "detector_threshold_selection": "validation F1, then precision, then higher threshold",
    "forecast_display_threshold": 0.5,
    "window_seconds": 5, "history_windows": 12, "forecast_bounds_seconds": [25, 30],
    "forecast_target": "client request starts of the episode active at decision_at",
}


def versions():
    return {
        "python": platform.python_version(),
        "sklearn": sklearn.__version__, "numpy": numpy.__version__,
        "scipy": scipy.__version__, "joblib": joblib.__version__,
    }


def current_schema():
    return {"detector": list(FEATURE_NAMES), "forecast": list(FORECAST_FEATURES)}


def cohort(rows, task):
    return [row for row in rows if row[f"{task}_x"] is not None and row[f"{task}_y"] is not None]


def fit(rows, task):
    if {row[f"{task}_y"] for row in rows} != {0, 1}:
        return None
    model = Pipeline([
        ("scale", StandardScaler()),
        ("model", LogisticRegression(C=SETTINGS["C"], max_iter=SETTINGS["max_iter"],
                                     random_state=SETTINGS["random_state"])),
    ])
    return model.fit([row[f"{task}_x"] for row in rows], [row[f"{task}_y"] for row in rows])


def probability(model, inputs):
    return float(model.predict_proba([inputs])[0, 1])


def choose_threshold(labels, probabilities):
    def rank(threshold):
        pairs = Counter((score >= threshold, bool(label)) for score, label in zip(probabilities, labels))
        tp, fp, fn = pairs[True, True], pairs[True, False], pairs[False, True]
        f1 = 2 * tp / (2 * tp + fp + fn)
        precision = tp / (tp + fp) if tp + fp else 0
        return f1, precision, threshold

    return max({0.0, 1.0, *probabilities}, key=rank)


def validate_dataset(dataset):
    if dataset.get("schema") != SCHEMA or dataset.get("provenance") not in {"recorded", "synthetic_test"}:
        raise ValueError("Неизвестный формат или происхождение набора")


def split_summary(dataset, reveal_test=True):
    result = {}
    for part in PARTITIONS:
        rows = [row for row in dataset["rows"] if row["split"] == part]
        run_ids = sorted({row["run_id"] for row in rows})
        group_ids = dataset["allocated_groups"][part]
        result[part] = {
            "runs": len(run_ids), "run_ids": run_ids,
            "groups": len(group_ids), "group_ids": group_ids,
            "windows": len(rows),
        }
        if part == "test" and not reveal_test:
            continue
        result[part]["positive_episodes"] = sum(episode["split"] == part for episode in dataset["episodes"])
        for task in ("detector", "forecast"):
            counts = Counter(row[f"{task}_y"] for row in cohort(rows, task))
            result[part][task] = {"negative": counts[0], "positive": counts[1], "total": sum(counts.values())}
        result[part]["normal_comparable_hours"] = union_hours(
            row for row in cohort(rows, "detector") if row["detector_y"] == 0
        )
    return result


def eligibility(dataset, reveal_test=False):
    validate_dataset(dataset)
    result = split_summary(dataset, reveal_test)
    reasons = [
        f"{part}: нужны пригодные окна детектора обоих классов"
        for part in ("train", "validation")
        if not (result[part]["detector"]["negative"] and result[part]["detector"]["positive"])
    ]
    return result, reasons


def train(dataset, output: Path, baseline_threshold=DEFAULT_THRESHOLD):
    baseline_threshold = positive_threshold(baseline_threshold)
    parts, reasons = eligibility(dataset)
    summary = {"status": "blocked" if reasons else "trained", "provenance": dataset["provenance"],
               "splits": parts, "reasons": reasons, "missing_evidence": MISSING_EVIDENCE if reasons else []}
    if reasons:
        return summary

    training = [row for row in dataset["rows"] if row["split"] == "train"]
    validation = cohort([row for row in dataset["rows"] if row["split"] == "validation"], "detector")
    detector = fit(cohort(training, "detector"), "detector")
    predictor = fit(cohort(training, "forecast"), "forecast")
    scores = [probability(detector, row["detector_x"]) for row in validation]
    threshold = choose_threshold([row["detector_y"] for row in validation], scores)
    if predictor is None:
        reasons.append("train: нужны оба известных исхода прогноза при полной истории")

    metadata = {
        "schema": ARTIFACT, "versions": versions(), "features": current_schema(), "source_feature_schema": FEATURE_SCHEMA,
        "dataset_sha256": digest(dataset), "split_sha256": dataset["split_sha256"],
        "provenance": dataset["provenance"], "settings": SETTINGS,
        "baseline_threshold": baseline_threshold, "detector_threshold": threshold,
        "has_forecast": predictor is not None,
        "splits": parts, "groups": dataset["allocated_groups"],
    }
    output.mkdir(parents=True, exist_ok=True)
    joblib.dump({"detector": detector, "forecast": predictor}, output / "pipeline.joblib.tmp")
    path = output / "pipeline.joblib"
    (output / "pipeline.joblib.tmp").replace(path)
    metadata["pipeline_sha256"] = file_digest(path)
    metadata["version"] = digest(metadata)
    write_json(output / "bundle.json", metadata)
    return {**summary, "version": metadata["version"], "detector_threshold": threshold,
            "forecast_trained": predictor is not None}


def metadata_for(artifact: Path):
    metadata = read_json(artifact / "bundle.json")
    if (metadata.get("schema") != ARTIFACT or metadata.get("features") != current_schema()
            or metadata.get("source_feature_schema") != FEATURE_SCHEMA
            or metadata.get("versions") != versions()):
        raise ValueError("Несовместимый формат артефакта, порядок признаков или окружение")
    identity = digest({key: value for key, value in metadata.items() if key != "version"})
    if metadata.get("version") != identity or metadata.get("pipeline_sha256") != file_digest(artifact / "pipeline.joblib"):
        raise ValueError("Контрольная сумма артефакта расходится")
    return metadata


def read_pipelines(artifact: Path):
    # joblib is only for the trusted, explicitly selected local training directory.
    return joblib.load(artifact / "pipeline.joblib")


def decision(model, inputs, threshold):
    if inputs is None:
        return "unavailable"
    return "alert" if probability(model, inputs) >= threshold else "normal"


def ratio(number, total):
    return number / total if total else None


def brier(labels, probabilities):
    return ratio(sum((label - score) ** 2 for label, score in zip(labels, probabilities)), len(labels))


def key(row):
    return row["run_id"], row["server_id"]


def alert_starts(rows, decisions):
    ordered = sorted(zip(rows, decisions), key=lambda pair: (*key(pair[0]), pair[0]["window_start"]))
    beginnings = []
    previous = None
    for row, outcome in ordered:
        if outcome != "alert":
            previous = None
            continue
        if previous is None or key(previous) != key(row) or previous["window_end"] != row["window_start"]:
            beginnings.append(row)
        previous = row
    return beginnings


def union_hours(rows):
    time_by_run = {}
    for row in rows:
        time_by_run.setdefault(row["run_id"], set()).add(row["window_start"])
    return sum(map(len, time_by_run.values())) * 5 / 3600


def detector_metrics(rows, decisions, episodes):
    pairs = [(row, outcome) for row, outcome in zip(rows, decisions)
             if row["detector_y"] is not None and outcome != "unavailable"]
    counts = Counter((row["detector_y"], outcome) for row, outcome in pairs)
    tp, fp, fn = counts[1, "alert"], counts[0, "alert"], counts[1, "normal"]
    alarms = alert_starts(rows, decisions)
    normal_hours = sum(row["detector_y"] == 0 for row, _ in pairs) * 5 / 3600
    false = sum(row["detector_y"] == 0 for row in alarms)
    delays = []
    for episode in episodes:
        start, last = utc(episode["started_at"]), utc(episode["last_sent_at"])
        candidates = [
            (utc(row["decision_at"]) - start).total_seconds()
            for row in alarms
            if key(row) == key(episode) and row["detector_y"] == 1
            and utc(row["decision_at"]) >= start
            and utc(row["window_start"]) <= last and utc(row["window_end"]) > start
        ]
        delays.append({
            **episode, "duration_seconds": (last - start).total_seconds(),
            "delay_seconds": min(candidates) if candidates else None,
        })
    long = [episode for episode in delays if episode["duration_seconds"] >= 15]
    long_in_10 = sum(episode["delay_seconds"] is not None and episode["delay_seconds"] <= 10 for episode in long)
    labelled = sum(row["detector_y"] is not None for row in rows)
    available = sum(outcome != "unavailable" for outcome in decisions)
    return {
        "eligible_windows": len(rows), "labelled_windows": labelled, "available_windows": available,
        "compared_windows": len(pairs), "decision_coverage": ratio(available, len(rows)),
        "precision": ratio(tp, tp + fp), "recall": ratio(tp, tp + fn),
        "episode_count": len(delays), "detected_episodes": sum(item["delay_seconds"] is not None for item in delays),
        "missed_episodes": sum(item["delay_seconds"] is None for item in delays),
        "long_episode_count": len(long), "long_detected_within_10_seconds": long_in_10,
        "long_detected_within_10_fraction": ratio(long_in_10, len(long)),
        "episodes": delays, "false_alert_episodes": false, "normal_exposure_source_hours": normal_hours,
        "false_alerts_per_normal_source_hour": ratio(false, normal_hours),
        "legitimate_surge_comparable_windows": sum(row.get("traffic") == "legitimate_surge" for row, _ in pairs),
        "false_alert_legitimate_surge_episodes": sum(
            row["detector_y"] == 0 and row.get("traffic") == "legitimate_surge" for row in alarms
        ),
        "undefined_reasons": [
            reason for absent, reason in (
                (not tp + fp, "Нет размеченных положительных решений для precision."),
                (not tp + fn, "Нет сравнимых положительных окон для recall."),
                (not normal_hours, "Нет подтверждённого нормального времени для частоты ложных тревог."),
                (not long, "Нет эпизодов от 15 с для критерия задержки."),
            ) if absent
        ],
    }


def forecast_metrics(test, test_decisions, development, detector, predictor, metadata, groups, episodes):
    test_triggered = [row for row, outcome in zip(test, test_decisions) if outcome == "alert"]
    eligible = cohort(test_triggered, "forecast")
    development_triggered = [
        row for row in cohort(development, "forecast")
        if decision(detector, row["detector_x"], metadata["detector_threshold"]) == "alert"
    ]
    reference = ratio(sum(row["forecast_y"] for row in development_triggered), len(development_triggered))
    labels = [row["forecast_y"] for row in eligible]
    scores = [probability(predictor, row["forecast_x"]) for row in eligible] if predictor is not None else []
    model_score = brier(labels, scores) if predictor is not None else None
    persist_score = brier(labels, [1.0] * len(labels))
    constant_score = brier(labels, [reference] * len(labels)) if reference is not None else None
    groups_by_outcome = {label: {groups[row["run_id"]] for row in eligible if row["forecast_y"] == label}
                         for label in (0, 1)}
    independent_outcomes = any(left != right for left, right in itertools.product(*groups_by_outcome.values()))
    reasons = []
    if metadata["provenance"] != "recorded":
        reasons.append("Синтетическая проверка кода.")
    if not independent_outcomes:
        reasons.append("Нет обоих исходов прогноза в независимых тестовых группах.")
    scores_by_method = {"model": model_score, "persistence": persist_score, "development_frequency": constant_score}
    if not valid_brier_scores(scores_by_method):
        reasons.append("Недостаточно данных или нет обученной модели для полного сравнения.")
    elif model_score >= min(persist_score, constant_score):
        reasons.append("Модель не улучшила Brier score обеих базовых оценок.")
    contexts = {"near_end": [], "within_episode_gap": []}
    by_source = {}
    for episode in episodes:
        by_source.setdefault(key(episode), []).append((utc(episode["started_at"]), utc(episode["last_sent_at"])))
    for row, score in zip(eligible, scores):
        if row["forecast_y"] != 0:
            continue
        moment = utc(row["decision_at"])
        target_end = horizon(moment)[1]
        for start, last in by_source.get(key(row), ()):
            if start <= moment <= last:
                context = "near_end" if last < target_end else "within_episode_gap"
                contexts[context].append(score)
                break
    return {
        "status": "blocked" if reasons else "admitted", "reasons": reasons,
        "test_detector_alert_windows": len(test_triggered), "common_target_windows": len(labels),
        "prediction_windows": len(scores), "coverage": ratio(len(scores), len(test_triggered)),
        "positive_targets": sum(labels), "negative_targets": len(labels) - sum(labels),
        "development_alert_windows": len(development_triggered), "development_frequency": reference,
        "brier": scores_by_method,
        "average_precision": float(average_precision_score(labels, scores)) if scores and set(labels) == {0, 1} else None,
        "near_stops_and_pauses": {
            name: {"windows": len(values), "model_brier": brier([0] * len(values), values)}
            for name, values in contexts.items()
        },
        "calibration_confirmed": False,
    }


def valid_brier_scores(scores):
    return all(type(value) in (float, int) and isfinite(value) and 0 <= value <= 1
               for value in (scores.get("model"), scores.get("persistence"), scores.get("development_frequency")))


def baseline_predictions(test, threshold):
    return [baseline_decision(
        row["detector_x"][REQUEST_COUNT] if row["detector_x"] is not None else None,
        row["coverage"], threshold,
    ) for row in test]


def map_points(test, baseline, learned):
    strata = defaultdict(list)
    for row, rule, logistic in zip(test, baseline, learned):
        x, traffic = row["detector_x"], row.get("traffic")
        if x is None or traffic is None:
            continue
        strata[traffic].append({
            **{name: row[name] for name in ("run_id", "server_id", "window_start", "window_end", "decision_at")},
            "request_count": x[REQUEST_COUNT], "unique_ips": x[UNIQUE_IPS],
            "features": dict(zip(FEATURE_NAMES, x, strict=True)),
            "traffic": traffic, "baseline": rule, "logistic": logistic,
        })
    limit = 90
    return [
        points[index * len(points) // min(limit, len(points))]
        for points in strata.values() for index in range(min(limit, len(points)))
    ], sum(map(len, strata.values()))


def evaluate(dataset, artifact: Path, baseline_threshold=None):
    parts, reasons = eligibility(dataset, reveal_test=True)
    test = [row for row in dataset["rows"] if row["split"] == "test"]
    episodes = [item for item in dataset["episodes"] if item["split"] == "test"]
    runs_with_attack = {item["run_id"] for item in episodes}
    normal = [row for row in test if row["detector_y"] == 0]
    normal_only = [row for row in normal if row["run_id"] not in runs_with_attack]
    normal_only_hours = union_hours(normal_only)
    comparable_normal_only_hours = union_hours(cohort(normal_only, "detector"))
    report = {
        "schema": EVALUATION_SCHEMA, "provenance": dataset["provenance"],
        "dataset_sha256": digest(dataset), "split_sha256": dataset["split_sha256"], "splits": parts,
        "stub_status": dataset["stub_status"], "independent_quality_confirmed": False,
        "normal_only_test_hours": normal_only_hours,
        "comparable_normal_only_test_hours": comparable_normal_only_hours,
        "labelled_normal_test_hours": union_hours(normal),
        "early_warning": {
            "status": "not_evaluated", "horizon_seconds": 30, "metrics": None,
            "reason": "Отдельный эксперимент с независимыми записями начала новых эпизодов ещё не выполнен.",
            "protocol": {
                "decision": "Спокойный момент без активной тревоги и размеченного активного эпизода.",
                "target": "Начало нового размеченного эпизода после решения и до истечения 30 с.",
                "metrics": ["Доля эпизодов с предупреждением до начала", "Время упреждения",
                            "Ложные предупреждения за час с доступной оценкой"],
            },
        },
    }
    if reasons:
        threshold = positive_threshold(DEFAULT_THRESHOLD if baseline_threshold is None else baseline_threshold)
        baseline = baseline_predictions(test, threshold)
        points, points_count = map_points(test, baseline, itertools.repeat(None))
        normal_only_baseline = baseline_predictions(normal_only, threshold)
        if comparable_normal_only_hours < 3:
            reasons.append("Менее 3 ч отдельно размеченного законного тестового фона с доступным решением.")
        if not any((utc(episode["last_sent_at"]) - utc(episode["started_at"])).total_seconds() >= 15
                   for episode in episodes):
            reasons.append("В тесте нет независимых эпизодов от 15 с.")
        return {
            **report, "status": "blocked", "reasons": reasons, "missing_evidence": MISSING_EVIDENCE,
            "experiment_status": "baseline_only" if test else "not_run",
            "baseline_threshold": threshold, "map_points": points, "map_window_count": points_count,
            "detector": {"count_threshold": detector_metrics(test, baseline, episodes), "logistic": None} if test else None,
            "normal_only_test_detector": {"count_threshold": detector_metrics(normal_only, normal_only_baseline, []),
                                          "logistic": None} if normal_only else None,
            "forecast": {"status": "blocked", "reasons": reasons,
                         "common_target_windows": 0, "positive_targets": 0, "negative_targets": 0,
                         "brier": {"model": None, "persistence": None, "development_frequency": None}},
        }

    metadata = metadata_for(artifact)
    if metadata["dataset_sha256"] != report["dataset_sha256"] or metadata["split_sha256"] != dataset["split_sha256"]:
        raise ValueError("Набор и разбиение отличаются от замороженного эксперимента")
    threshold = metadata["baseline_threshold"]
    if baseline_threshold is not None and positive_threshold(baseline_threshold) != threshold:
        raise ValueError("Порог базового правила уже зафиксирован в обученном артефакте")
    pipelines = read_pipelines(artifact)
    detector, predictor = pipelines["detector"], pipelines["forecast"]
    dev = [row for row in dataset["rows"] if row["split"] != "test"]
    baseline = baseline_predictions(test, threshold)
    learned = [decision(detector, row["detector_x"], metadata["detector_threshold"]) for row in test]
    points, points_count = map_points(test, baseline, learned)
    learned_metrics = detector_metrics(test, learned, episodes)
    normal_baseline = detector_metrics(normal_only, baseline_predictions(normal_only, threshold), [])
    normal_learned = detector_metrics(
        normal_only, [decision(detector, row["detector_x"], metadata["detector_threshold"]) for row in normal_only], []
    )
    groups = {item["run_id"]: item["group"] for item in dataset["inventory"] if "group" in item}
    forecast = forecast_metrics(test, learned, dev, detector, predictor, metadata, groups, episodes)
    comparable_test = {row["detector_y"] for row in cohort(test, "detector")} == {0, 1}
    reasons = []
    if dataset["provenance"] != "recorded":
        reasons.append("Синтетическая проверка кода.")
    if not comparable_test:
        reasons.append("В независимом тесте нет сравнимых окон обоих классов.")
    if comparable_normal_only_hours < 3:
        reasons.append("Менее 3 ч отдельно размеченного законного тестового фона с доступным решением.")
    if not learned_metrics["long_episode_count"]:
        reasons.append("В тесте нет независимых эпизодов от 15 с.")
    elif len({groups[episode["run_id"]] for episode in learned_metrics["episodes"]
              if episode["duration_seconds"] >= 15}) < 2:
        reasons.append("Длинные тестовые эпизоды представлены только одной независимой группой.")
    detector_comparable = dataset["provenance"] == "recorded" and comparable_test
    target_met = (
        not reasons and normal_learned["false_alerts_per_normal_source_hour"] is not None
        and normal_learned["false_alerts_per_normal_source_hour"] <= 1
        and learned_metrics["long_detected_within_10_fraction"] >= 0.8
    )
    if not detector_comparable and forecast["status"] == "admitted":
        forecast["status"] = "blocked"
        forecast["reasons"].append("Недостаточно данных для независимой проверки детектора.")
    report.update({
        "status": "evaluated" if detector_comparable else "blocked",
        "experiment_status": "evaluated",
        "model_version": metadata["version"], "reasons": reasons,
        "baseline_threshold": threshold, "map_points": points, "map_window_count": points_count,
        "independent_quality_confirmed": bool(target_met),
        "detector_test_comparable": detector_comparable,
        "detector": {"count_threshold": detector_metrics(test, baseline, episodes), "logistic": learned_metrics},
        "normal_only_test_detector": {"count_threshold": normal_baseline, "logistic": normal_learned},
        "forecast": forecast,
    })
    write_json(artifact / "evaluation.json", report)
    return report
