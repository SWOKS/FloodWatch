"""Fit three synthetic-only tasks and evaluate the frozen test split."""

from collections import Counter
from statistics import median

import joblib
from sklearn.ensemble import GradientBoostingClassifier
from sklearn.metrics import average_precision_score

from ..replay import DEFAULT_THRESHOLD
from .data import digest, file_digest, read_json, write_json
from .experiment import alert_starts, baseline_predictions, brier, choose_threshold, cohort, current_schema
from .experiment import detector_metrics, fit, key, ratio, versions
from .inputs import WINDOW, utc
from .offline_data import ONSET_HORIZON, class_overlap, validate_dataset


ARTIFACT = "floodwatch_offline_model_v1"
REPORT = "floodwatch_offline_report_v1"
BOOSTING_GROUP_MINIMUM = {"train": 8, "validation": 4}
BOOSTING_CLASS_GROUP_MINIMUM = {"train": 3, "validation": 2}
BOOSTING_OPTIONS = {
    "n_estimators": 60, "max_depth": 2, "learning_rate": 0.05, "min_samples_leaf": 15, "random_state": 0,
}


def probabilities(rows, model, input_field):
    scores = [None] * len(rows)
    available = [index for index, row in enumerate(rows) if row[input_field] is not None]
    if model is not None and available:
        predicted = model.predict_proba([rows[index][input_field] for index in available])[:, 1]
        for index, score in zip(available, predicted, strict=True):
            scores[index] = float(score)
    return scores


def detector_decisions(rows, model, threshold):
    return ["unavailable" if score is None else "alert" if score >= threshold else "normal"
            for score in probabilities(rows, model, "detector_x")]


def validation_threshold(rows, labels_field, inputs_field, model):
    return choose_threshold([row[labels_field] for row in rows], probabilities(rows, model, inputs_field))


def boost_eligibility(train_detector, validation_detector):
    support = {}
    for part, rows in (("train", train_detector), ("validation", validation_detector)):
        support[part] = {
            "groups": len({row["group"] for row in rows}),
            "negative_groups": len({row["group"] for row in rows if row["detector_y"] == 0}),
            "positive_groups": len({row["group"] for row in rows if row["detector_y"] == 1}),
        }
    insufficient = [
        part for part, counts in support.items()
        if counts["groups"] < BOOSTING_GROUP_MINIMUM[part]
        or min(counts["negative_groups"], counts["positive_groups"]) < BOOSTING_CLASS_GROUP_MINIMUM[part]
    ]
    return {
        "status": "skipped" if insufficient else "eligible",
        "support": support, "minimum_groups": BOOSTING_GROUP_MINIMUM,
        "minimum_groups_per_class": BOOSTING_CLASS_GROUP_MINIMUM,
        "reason": f"Недостаточно независимых групп: {', '.join(insufficient)}" if insufficient else None,
    }


def alerted(rows, decisions):
    return [row for row, decision in zip(rows, decisions, strict=True) if decision == "alert"]


def onset_opportunities(rows, decisions):
    """Apply the detector gate and retrospective eligibility without using labels as inputs."""
    return [
        row for row, decision in zip(rows, decisions, strict=True)
        if decision == "normal" and "episode_already_active_at_decision" not in row["exclusions"]["onset"]
    ]


def onset_training_rows(rows, decisions):
    return [
        {**row, "onset_x": row["forecast_x"]} for row in onset_opportunities(rows, decisions)
        if row["forecast_x"] is not None and row["onset_y"] is not None
    ]


def train(dataset, artifact):
    validate_dataset(dataset)
    training = [row for row in dataset["rows"] if row["split"] == "train"]
    validation = [row for row in dataset["rows"] if row["split"] == "validation"]
    train_detector, val_detector = cohort(training, "detector"), cohort(validation, "detector")
    if any({row["detector_y"] for row in rows} != {0, 1} for rows in (train_detector, val_detector)):
        raise ValueError("Для детектора нужны оба класса в train и validation")
    logistic = fit(train_detector, "detector")
    thresholds = {"logistic": validation_threshold(val_detector, "detector_y", "detector_x", logistic)}
    boost = boost_eligibility(train_detector, val_detector)
    boosting = None
    if boost["status"] == "eligible":
        boosting = GradientBoostingClassifier(**BOOSTING_OPTIONS).fit(
            [row["detector_x"] for row in train_detector], [row["detector_y"] for row in train_detector],
        )
        thresholds["boosting"] = validation_threshold(val_detector, "detector_y", "detector_x", boosting)

    train_decisions = detector_decisions(training, logistic, thresholds["logistic"])
    val_decisions = detector_decisions(validation, logistic, thresholds["logistic"])
    train_continuation = cohort(alerted(training, train_decisions), "forecast")
    val_continuation = cohort(alerted(validation, val_decisions), "forecast")
    development_continuation = train_continuation + val_continuation
    reference = ratio(sum(row["forecast_y"] for row in development_continuation), len(development_continuation))
    continuation = fit(train_continuation, "forecast")

    train_onset = onset_training_rows(training, train_decisions)
    val_onset = onset_training_rows(validation, val_decisions)
    onset = fit(train_onset, "onset")
    if onset is not None and {row["onset_y"] for row in val_onset} == {0, 1}:
        thresholds["onset"] = validation_threshold(val_onset, "onset_y", "onset_x", onset)
    else:
        onset = None

    artifact.mkdir(parents=True, exist_ok=True)
    joblib.dump({"logistic": logistic, "boosting": boosting, "continuation": continuation, "onset": onset},
                artifact / "pipeline.joblib.tmp")
    model_path = artifact / "pipeline.joblib"
    (artifact / "pipeline.joblib.tmp").replace(model_path)
    metadata = {
        "schema": ARTIFACT, "provenance": "synthetic_test", "versions": versions(),
        "features": current_schema(), "pipeline_sha256": file_digest(model_path),
        "dataset_sha256": digest(dataset), "split_sha256": dataset["split_sha256"],
        "manifest_sha256": dataset["manifest_sha256"], "thresholds": thresholds,
        "count_baseline_threshold": DEFAULT_THRESHOLD, "forecast_gate": "always use frozen logistic detector",
        "threshold_selection": "validation F1, then precision, then higher threshold",
        "fixed_boosting_options": BOOSTING_OPTIONS, "boosting_eligibility": boost,
        "continuation_development_alert_windows": len(development_continuation),
        "continuation_development_frequency": reference,
        "train_continuation_windows": len(train_continuation), "validation_continuation_windows": len(val_continuation),
        "train_onset_windows": len(train_onset), "validation_onset_windows": len(val_onset),
        "continuation_trained": continuation is not None, "onset_trained": onset is not None,
    }
    metadata["version"] = digest(metadata)
    write_json(artifact / "bundle.json", metadata)
    return {"status": "trained", **metadata}


def continuation_metrics(rows, decisions, model, metadata):
    triggers = alerted(rows, decisions)
    common = cohort(triggers, "forecast")
    labels = [row["forecast_y"] for row in common]
    scores = probabilities(common, model, "forecast_x") if model is not None else []
    reference = metadata["continuation_development_frequency"]
    no_active = sum("no_active_episode_at_decision" in row["exclusions"]["continuation"] for row in triggers)
    return {
        "status": "evaluated" if labels and scores and reference is not None else "insufficient_data",
        "detector_alert_windows": len(triggers),
        "alerts_without_active_episode": no_active,
        "exclusion_reasons_on_alerts": dict(Counter(reason for row in triggers
                                                    for reason in row["exclusions"]["continuation"])),
        "common_target_windows": len(common), "groups": len({row["group"] for row in common}),
        "positive_targets": sum(labels), "negative_targets": len(labels) - sum(labels),
        "target_coverage": ratio(len(common), len(triggers)),
        "prediction_coverage": ratio(len(scores), len(triggers)),
        "development_alert_windows": metadata["continuation_development_alert_windows"],
        "development_frequency": reference,
        "brier": {
            "model": brier(labels, scores) if scores else None,
            "persistence": brier(labels, [1.0] * len(labels)),
            "development_frequency": brier(labels, [reference] * len(labels)) if reference is not None else None,
        },
        "average_precision": float(average_precision_score(labels, scores)) if scores and set(labels) == {0, 1} else None,
    }


def onset_metrics(rows, decisions, model, threshold, episodes):
    opportunities = onset_opportunities(rows, decisions)
    usable = [row for row in opportunities if row["forecast_x"] is not None]
    known = [row for row in usable if row["onset_y"] is not None]
    warning_rows = [
        row for row, score in zip(usable, probabilities(usable, model, "forecast_x"), strict=True)
        if score is not None and score >= threshold
    ]
    eligible_episodes = {(*key(row), row["onset_episode_id"]) for row in known if row["onset_y"] == 1}
    matches = {}
    for row in warning_rows:
        if row["onset_y"] == 1:
            episode_key = *key(row), row["onset_episode_id"]
            moment = utc(row["decision_at"])
            if episode_key not in matches or moment < matches[episode_key]:
                matches[episode_key] = moment

    leads, details = [], []
    for episode in episodes:
        episode_key = *key(episode), episode["episode_id"]
        warning = matches.get(episode_key)
        lead = (utc(episode["started_at"]) - warning).total_seconds() if warning is not None else None
        if lead is not None:
            leads.append(lead)
        details.append({
            **episode, "had_eligible_decision": episode_key in eligible_episodes,
            "first_warning_at": warning.isoformat() if warning is not None else None, "lead_seconds": lead,
        })
    eligible = sum(item["had_eligible_decision"] for item in details)
    false_warnings = sum(row["onset_y"] == 0 for row in warning_rows)
    negatives = sum(row["onset_y"] == 0 for row in known)
    exposure = len(known) * WINDOW.total_seconds() / 3600 if model is not None else 0
    negative_exposure = negatives * WINDOW.total_seconds() / 3600 if model is not None else 0
    return {
        "status": "evaluated" if model is not None and known else "insufficient_data",
        "horizon_seconds": int(ONSET_HORIZON.total_seconds()),
        "detector_calm_and_no_active_episode_windows": len(opportunities),
        "exclusions": {
            "detector_alert": sum(outcome == "alert" for outcome in decisions),
            "detector_unavailable": sum(outcome == "unavailable" for outcome in decisions),
            "episode_already_active_with_calm_detector": sum(
                decision == "normal" and "episode_already_active_at_decision" in row["exclusions"]["onset"]
                for row, decision in zip(rows, decisions, strict=True)
            ),
            "no_full_history_after_calm_gate": len(opportunities) - len(usable),
            "unknown_outcome_with_input": len(usable) - len(known),
        },
        "decisions_with_full_history": len(usable), "decisions_with_known_outcome": len(known),
        "positive_targets": len(known) - negatives, "negative_targets": negatives,
        "issued_warning_windows": len(warning_rows),
        "true_warning_windows": sum(row["onset_y"] == 1 for row in warning_rows),
        "censored_warning_windows": sum(row["onset_y"] is None for row in warning_rows),
        "false_warning_windows": false_warnings,
        "known_outcome_source_hours": exposure, "negative_outcome_source_hours": negative_exposure,
        "false_warnings_per_evaluable_source_hour": ratio(false_warnings, exposure),
        "false_warnings_per_negative_source_hour": ratio(false_warnings, negative_exposure),
        "episodes": len(details), "episodes_with_evaluable_opportunity": eligible,
        "episodes_warned_before_start": len(leads),
        "fraction_warned_before_start": ratio(len(leads), len(details)) if model is not None else None,
        "fraction_warned_of_evaluable": ratio(len(leads), eligible) if model is not None else None,
        "lead_seconds": {"min": min(leads), "median": median(leads), "max": max(leads)} if leads else None,
        "episode_details": details,
    }


def evaluate_slice(rows, episodes, models, metadata):
    thresholds = metadata["thresholds"]
    decisions = {
        "count_threshold": baseline_predictions(rows, metadata["count_baseline_threshold"]),
        "logistic": detector_decisions(rows, models["logistic"], thresholds["logistic"]),
    }
    if models["boosting"] is not None:
        decisions["boosting"] = detector_decisions(rows, models["boosting"], thresholds["boosting"])
    metrics = {}
    for method, outcomes in decisions.items():
        metrics[method] = detector_metrics(rows, outcomes, episodes)
        metrics[method]["alert_starts_without_client_label"] = sum(
            row["detector_y"] is None for row in alert_starts(rows, outcomes)
        )
    return {
        "runs": len({row["run_id"] for row in rows}), "groups": len({row["group"] for row in rows}),
        "families": sorted({row["family"] for row in rows}),
        "windows": len(rows), "detector_windows_with_input": sum(row["detector_x"] is not None for row in rows),
        "traffic_overlap": class_overlap(rows), "detector": metrics,
        "continuation": continuation_metrics(rows, decisions["logistic"], models["continuation"], metadata),
        "early_warning": onset_metrics(rows, decisions["logistic"], models["onset"], thresholds.get("onset"), episodes),
    }


def evaluate(dataset, artifact):
    validate_dataset(dataset)
    metadata = read_json(artifact / "bundle.json")
    model_path = artifact / "pipeline.joblib"
    if (
        metadata.get("schema") != ARTIFACT or metadata.get("provenance") != "synthetic_test"
        or metadata.get("versions") != versions() or metadata.get("features") != current_schema()
        or metadata.get("pipeline_sha256") != file_digest(model_path)
        or metadata.get("version") != digest({k: v for k, v in metadata.items() if k != "version"})
    ):
        raise ValueError("Несовместимый артефакт или неверная контрольная сумма")
    if (
        metadata["dataset_sha256"] != digest(dataset) or metadata["split_sha256"] != dataset["split_sha256"]
        or metadata["manifest_sha256"] != dataset["manifest_sha256"]
    ):
        raise ValueError("Набор и разбиение отличаются от замороженного эксперимента")
    # joblib is only for the trusted, explicitly selected local training directory.
    models = joblib.load(model_path)
    rows = [row for row in dataset["rows"] if row["split"] == "test"]
    episodes = [item for item in dataset["episodes"] if item["split"] == "test"]
    holdout = set(dataset["manifest"]["holdout_families"])
    holdout_rows = [row for row in rows if row["family"] in holdout]
    holdout_ids = {row["run_id"] for row in holdout_rows}
    return {
        "schema": REPORT, "provenance": "synthetic_test", "status": "evaluated",
        "independent_quality_confirmed": False, "model_version": metadata["version"],
        "dataset_sha256": metadata["dataset_sha256"], "split_sha256": metadata["split_sha256"],
        "seed": dataset["manifest"]["seed"], "holdout_families": sorted(holdout),
        "thresholds": {"count_threshold": DEFAULT_THRESHOLD, **metadata["thresholds"]},
        "boosting_eligibility": metadata["boosting_eligibility"],
        "protocol": {
            "detector": "Закрытое 5-с окно. Precision, recall и экспозиция используют общие окна с известной "
                        "меткой и полным журналом. Непрерывная серия положительных решений образует одну тревогу, "
                        "включая решения с неизвестной клиентской меткой.",
            "continuation": "12 полных соседних окон; срабатывание логистики; старт запроса текущего эпизода "
                            "в [decision_at+25 с, decision_at+30 с). Сравнение на одной когорте.",
            "early_warning": "12 полных соседних окон; спокойная логистика и ретроспективно ни одного активного "
                             "эпизода. Новое начало строго между decision_at и decision_at+30 с. При неполном "
                             "горизонте без известного начала метка неизвестна.",
            "early_warning_count": "Каждое окно с предупреждением учитывается отдельно. Оно сопоставляется "
                                   "первому новому эпизоду внутри горизонта; упреждение от первого выданного "
                                   "предупреждения. Час экспозиции — 720 подходящих 5-с решений с известным "
                                   "исходом; также указана частота по часам отрицательных исходов.",
        },
        "test": evaluate_slice(rows, episodes, models, metadata),
        "holdout_test": evaluate_slice(
            holdout_rows, [item for item in episodes if item["run_id"] in holdout_ids], models, metadata,
        ),
    }
