"""Publish experiment results with their original data provenance."""

from datetime import datetime

from .data import digest, read_json


MODEL_REPORT_SCHEMA = "floodwatch_model_report_v1"
OFFLINE_REPORT_SCHEMA = "floodwatch_offline_report_v1"
VALIDATION_REPORT_SCHEMA = "floodwatch_model_report_v2"
PILOT_PROFILES = ("pauses", "mixed", "peaks")


def frozen_report(real_path, synthetic_path):
    from .experiment import EVALUATION_SCHEMA

    if real_path is None and synthetic_path is None:
        raise ValueError("Укажи результат реального или синтетического эксперимента")

    def evaluation(path, provenance):
        if path is None:
            return None
        document = read_json(path)
        if document.get("schema") != EVALUATION_SCHEMA or document.get("provenance") != provenance:
            raise ValueError(f"{path}: не совпали версия или происхождение отчёта {provenance}")
        return document

    report = {
        "schema": MODEL_REPORT_SCHEMA,
        "recorded": evaluation(real_path, "recorded"),
        "synthetic": evaluation(synthetic_path, "synthetic_test"),
    }
    return {**report, "version": digest(report)}


def has_objects(obj, fields):
    return isinstance(obj, dict) and all(isinstance(obj.get(field), dict) for field in fields)


def has_rows(obj, field):
    return isinstance(obj.get(field), list) and all(isinstance(row, dict) for row in obj[field])


def has_text(obj, fields):
    return all(isinstance(obj.get(field), str) for field in fields)


def timestamps(obj, fields):
    try:
        return all(datetime.fromisoformat(obj[field]).utcoffset() is not None for field in fields)
    except (KeyError, TypeError, ValueError):
        return False


def offline_slice_ready(report_slice):
    if not has_objects(report_slice, ("detector", "continuation", "early_warning")):
        return False
    detector = report_slice["detector"]
    return (
        has_objects(detector, ("count_threshold", "logistic"))
        and all(
            isinstance(metrics, dict) and has_rows(metrics, "episodes")
            and all(timestamps(episode, ("started_at",)) for episode in metrics["episodes"])
            for metrics in detector.values()
        )
        and has_objects(report_slice["continuation"], ("brier",))
        and "lead_seconds" in report_slice["early_warning"]
        and (report_slice["early_warning"]["lead_seconds"] is None
             or has_objects(report_slice["early_warning"], ("lead_seconds",)))
    )


def matching_inventory(inventory, offline):
    if not has_objects(inventory, ("partitions",)):
        return False
    partitions = inventory["partitions"]
    families = inventory.get("holdout_families")
    return (
        inventory.get("provenance") == "synthetic_test"
        and inventory.get("status") == "prepared"
        and all(inventory.get(key) is not None and inventory.get(key) == offline.get(key)
                for key in ("seed", "split_sha256"))
        and isinstance(families, list) and all(isinstance(family, str) for family in families)
        and sorted(families) == offline.get("holdout_families")
        and set(partitions) == {"train", "validation", "test"}
        and all(
            isinstance(part, dict) and has_rows(part, "runs")
            and all(has_text(run, ("run_id", "group", "family")) for run in part["runs"])
            for part in partitions.values()
        )
    )


def pilot_ready(pilot):
    if not has_objects(pilot, ("example",)) or not has_rows(pilot, "profiles"):
        return False
    example = pilot["example"]
    return (
        [profile.get("profile") for profile in pilot["profiles"]] == list(PILOT_PROFILES)
        and type(pilot.get("threshold")) is int and pilot["threshold"] == 30
        and has_text(pilot, ("group",)) and bool(pilot["group"].strip())
        and all(has_objects(profile, ("coverage", "classes", "at_or_above_threshold_by_coverage"))
                for profile in pilot["profiles"])
        and has_objects(example, ("features",))
        and has_text(example, ("run_id", "server_id"))
        and example["run_id"] == pilot["profiles"][0].get("run_id")
        and example.get("label") == "legitimate_surge" and example.get("threshold_decision") == "alert"
        and timestamps(example, ("window_start", "window_end", "decision_at"))
    )


def report_payload(report):
    """Keep the original contract and reject incompatible research reports."""
    if not isinstance(report, dict):
        raise ValueError("Отчёт должен быть JSON-объектом")
    schema = report.get("schema")
    if schema == MODEL_REPORT_SCHEMA:
        return report
    if schema == OFFLINE_REPORT_SCHEMA and (
        report.get("provenance") == "synthetic_test"
        and report.get("independent_quality_confirmed") is False
        and isinstance(report.get("model_version"), str)
        and type(report.get("seed")) is int
        and has_objects(report, ("thresholds",))
        and type(report["thresholds"].get("count_threshold")) is int
        and isinstance(report.get("holdout_families"), list)
        and all(isinstance(family, str) for family in report["holdout_families"])
        and all(offline_slice_ready(report.get(key)) for key in ("test", "holdout_test"))
    ):
        return report
    if schema == VALIDATION_REPORT_SCHEMA:
        legacy = report.get("legacy")
        offline = report.get("offline")
        inventory = report.get("inventory")
        pilot = report.get("pilot")
        if (
            isinstance(report.get("version"), str)
            and isinstance(legacy, dict) and legacy.get("schema") == MODEL_REPORT_SCHEMA
            and isinstance(offline, dict) and offline.get("schema") == OFFLINE_REPORT_SCHEMA
            and matching_inventory(inventory, offline) and pilot_ready(pilot)
        ):
            report_payload(offline)
            return report
    raise ValueError("Неизвестная или несовместимая схема отчёта")


def verified_pilot(evidence):
    """Publish only aggregates and the reviewed example, without local paths."""
    if not has_objects(evidence, ("runs",)):
        raise ValueError("Ожидается результат сверки записей")
    campaign = evidence.get("pilot_group")
    if type(evidence.get("threshold")) is not int or evidence["threshold"] != 30 or (
        not isinstance(campaign, str) or not campaign.strip()
    ):
        raise ValueError("В сверке пилота отсутствует общая группа или порог 30")
    runs = evidence["runs"]
    if set(runs) - {"three_hour"} != set(PILOT_PROFILES):
        raise ValueError("Сверка должна содержать профили pauses, mixed и peaks")
    profiles = []
    for name in PILOT_PROFILES:
        run = runs[name]
        if run.get("manifest_complete") is not True:
            raise ValueError(f"Манифест прогона {name} ещё не завершён")
        profiles.append({
            "profile": name,
            **{key: run[key] for key in (
                "run_id", "duration_seconds", "verified_requests", "observed_windows", "coverage",
                "missing_request_count_windows", "labelled_comparable_windows", "comparable_exposure_hours",
                "classes", "minimum_requests", "maximum_requests", "at_or_above_threshold_by_coverage",
                "false_alert_windows", "false_alert_series", "false_alert_series_per_hour",
            )},
        })
    example = runs["pauses"]["example"]
    if (
        example.get("run_id") != runs["pauses"]["run_id"]
        or example.get("label") != "legitimate_surge"
        or example.get("threshold_decision") != "alert"
        or example["features"]["request_count"] < evidence["threshold"]
    ):
        raise ValueError("Пример должен быть подтверждённым законным всплеском с пороговой тревогой")
    return {
        "group": campaign, "threshold": evidence["threshold"], "profiles": profiles,
        "example": {key: example[key] for key in (
            "run_id", "server_id", "window_start", "window_end", "decision_at",
            "features", "label", "threshold_decision",
        )},
    }


def compose_report(legacy_path, offline_path, inventory_path, recordings_path):
    legacy = report_payload(read_json(legacy_path))
    offline = report_payload(read_json(offline_path))
    inventory = read_json(inventory_path)
    if legacy["schema"] != MODEL_REPORT_SCHEMA or offline["schema"] != OFFLINE_REPORT_SCHEMA:
        raise ValueError("Для сборки нужны прежний отчёт и отчёт офлайн-эксперимента")
    if not matching_inventory(inventory, offline):
        raise ValueError("Инвентарь не соответствует офлайн-отчёту")
    report = {
        "schema": VALIDATION_REPORT_SCHEMA, "legacy": legacy, "offline": offline,
        "inventory": inventory, "pilot": verified_pilot(read_json(recordings_path)),
    }
    return report_payload({**report, "version": digest(report)})
