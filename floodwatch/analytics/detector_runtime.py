"""Load a locally produced detector for causal comparison and gated alerting."""

import logging
from math import isfinite

from .data import digest, file_digest, read_json
from .experiment import current_schema, probability, versions
from .inputs import InputHistory
from .runtime import BLOCKED, status


LOGGER = logging.getLogger(__name__)
BUNDLE_SCHEMA = "floodwatch_detector_bundle_v1"
REPORT_SCHEMA = "floodwatch_detector_comparison_v1"
MODEL_LABELS = {
    "logistic": "Логистическая регрессия",
    "boosting": "Градиентный бустинг",
}
COMPARISON = "comparison"
ALERTS = "alerts"
MIN_POSITIVE_GROUPS = 3
MIN_LONG_EPISODES = 10
MIN_NORMAL_HOURS = 3


def detector_admitted(report, model):
    """Require linked, comparable real evidence for the selected model."""
    admission = report["admission"]
    cohorts = report["cohorts"]
    normal = (cohorts["real_normal"].get("metrics") or {}).get(model) or {}
    flood = (cohorts["real_flood"].get("metrics") or {}).get(model) or {}
    hours = normal.get("normal_exposure_source_hours")
    long_episodes = flood.get("long_episode_count")
    fast = flood.get("long_detected_within_10_seconds")
    false_series = normal.get("false_alert_episodes")
    groups = admission.get("independent_positive_groups")
    return (
        admission.get("status") == "eligible"
        and admission.get("real_test_verified") is True
        and type(groups) is int and groups >= MIN_POSITIVE_GROUPS
        and type(hours) in (float, int) and isfinite(hours) and hours >= MIN_NORMAL_HOURS
        and type(long_episodes) is int and long_episodes >= MIN_LONG_EPISODES
        and type(fast) is int and 0 <= fast <= long_episodes and fast * 5 >= long_episodes * 4
        and type(false_series) is int and 0 <= false_series <= hours
        and hours == admission.get("normal_hours")
        and long_episodes == admission.get("long_episode_count")
        and fast == admission.get("detected_in_10")
        and false_series == admission.get("false_series")
    )


class ComparisonDetector:
    def __init__(self, pipeline, metadata, report, requested_mode, legacy):
        self.pipeline = pipeline
        self.version = metadata["version"]
        self.report = report
        self.selected = metadata["selected"]
        self.cutoff = metadata["models"][self.selected]["cutoff"]
        self.legacy = legacy
        self.admitted = detector_admitted(report, self.selected)
        self.mode = ALERTS if self.admitted and requested_mode == ALERTS else COMPARISON

    def status(self):
        return {
            **status(self.legacy),
            "detector_method": MODEL_LABELS[self.selected],
            "model_version": self.version,
            "detector_mode": self.mode,
            "detector_cutoff": self.cutoff,
            "detector_admitted": self.admitted,
            "detector_reason": (
                None if self.admitted
                else self.report["admission"].get("reason") or "Нет подтверждённого независимого реального теста."
            ),
        }

    def new_assessor(self):
        history = InputHistory()
        legacy_assess = self.legacy.new_assessor() if self.legacy is not None else None

        def assess(row):
            detector_x, _ = history.append(row)
            score = None
            detector_reason = None
            if detector_x is not None:
                try:
                    score = probability(self.pipeline, detector_x)
                    if not isfinite(score) or not 0 <= score <= 1:
                        raise ValueError("Модель вернула недопустимую оценку")
                except Exception:
                    LOGGER.exception("Не удалось рассчитать оценку детектора")
                    score = None
                    detector_reason = "Модель не рассчитала оценку. Действует пороговое правило."
            outcome = "unavailable" if score is None else "alert" if score >= self.cutoff else "normal"
            forecast = legacy_assess(row) if legacy_assess else {}
            return {
                "model_version": self.version,
                "detector_method": MODEL_LABELS[self.selected],
                "detector_score": score,
                "detector_cutoff": self.cutoff,
                "detector_mode": self.mode,
                "detector_reason": detector_reason,
                "decision": outcome,
                "forecast_status": forecast.get("forecast_status", BLOCKED),
                "forecast": forecast.get("forecast"),
            }

        return assess


def load_detector(path, requested_mode, legacy=None):
    """Compare only after validating identity, feature order and report binding."""
    import joblib

    frozen_path = path / "frozen.json"
    frozen = read_json(frozen_path)
    report = read_json(path / "report.json")
    metadata = {k: v for k, v in frozen.items() if k != "version"}
    if (
        metadata.get("schema") != BUNDLE_SCHEMA
        or frozen.get("version") != digest(metadata)
        or metadata.get("provenance") not in {"synthetic_test", "recorded"}
        or metadata.get("features") != current_schema()["detector"]
        or metadata.get("versions") != versions()
        or metadata.get("selected") not in MODEL_LABELS
    ):
        raise ValueError("Манифест детектора несовместим с текущим приложением")
    selected = metadata["selected"]
    cutoff = metadata["models"][selected]["cutoff"]
    bundle_path = path / "pipeline.joblib"
    if (
        type(cutoff) not in (float, int) or not 0 <= cutoff <= 1
        or metadata.get("pipeline_sha256") != file_digest(bundle_path)
        or report.get("schema") != REPORT_SCHEMA
        or report.get("model_version") != frozen["version"]
        or report.get("frozen_sha256") != file_digest(frozen_path)
        or not all(isinstance(report.get(key), dict) for key in ("admission", "partitions", "cohorts"))
    ):
        raise ValueError("Pipeline или отчёт не соответствует манифесту детектора")
    pipeline = joblib.load(bundle_path)[selected]
    if list(pipeline.classes_) != [0, 1] or pipeline.n_features_in_ != len(metadata["features"]):
        raise ValueError("Pipeline не поддерживает ожидаемые признаки и классы")
    return ComparisonDetector(pipeline, frozen, report, requested_mode, legacy)
