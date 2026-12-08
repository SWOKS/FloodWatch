"""Optional replay assessment using an explicitly selected local bundle."""

from .data import read_json
from .inputs import InputHistory, horizon, utc


BLOCKED = "Прогноз не допущен"
BASELINE_METHOD = "Пороговое правило"
LEARNED_METHOD = "Логистическая регрессия по access.log"


def status(analytics=None):
    if analytics is not None:
        return analytics.status()
    return {
        "detector_method": BASELINE_METHOD,
        "model_version": None,
        "forecast_admitted": False,
        "forecast_status": BLOCKED,
        "reason": "Нет допущенной модели с независимой проверкой прогноза.",
    }


class ReplayAnalytics:
    def __init__(self, models, metadata, forecast_admitted, forecast_calibrated=False):
        self.models = models
        self.version = metadata["version"]
        self.threshold = metadata["detector_threshold"]
        self.forecast_threshold = metadata["settings"]["forecast_display_threshold"]
        self.forecast_admitted = forecast_admitted
        self.forecast_calibrated = forecast_calibrated

    def status(self):
        return {
            "detector_method": LEARNED_METHOD,
            "model_version": self.version,
            "forecast_admitted": self.forecast_admitted,
            "forecast_status": "Прогноз допущен" if self.forecast_admitted else BLOCKED,
            "reason": None if self.forecast_admitted else "Нет подтверждённого выигрыша над обеими базовыми оценками.",
        }

    def new_assessor(self):
        from .experiment import probability

        history = InputHistory()

        def assess(row):
            detector_x, forecast_x = history.append(row)
            score = probability(self.models["detector"], detector_x) if detector_x is not None else None
            if score is None:
                outcome = "unavailable"
            else:
                outcome = "alert" if score >= self.threshold else "normal"

            result = {
                "model_version": self.version, "detector_method": LEARNED_METHOD,
                "detector_score": score, "decision": outcome,
                "forecast_status": BLOCKED, "forecast": None,
            }
            if self.forecast_admitted:
                result["forecast_status"] = (
                    "Ожидание тревоги детектора" if outcome != "alert"
                    else "Прогрев или пропуск 12 окон"
                )
                if outcome == "alert" and forecast_x is not None:
                    start, end = horizon(utc(row["decision_at"]))
                    forecast_score = probability(self.models["forecast"], forecast_x)
                    result["forecast_status"] = "Оценка прогноза доступна"
                    result["forecast"] = {
                        "window_start": start.isoformat(), "window_end": end.isoformat(),
                        "expected": forecast_score >= self.forecast_threshold,
                    }
                    if self.forecast_calibrated:
                        result["forecast"]["score"] = forecast_score
            return result
        return assess


def load_analytics(path):
    if path is None:
        return None
    from .experiment import EVALUATION_SCHEMA, metadata_for, read_pipelines, valid_brier_scores

    metadata = metadata_for(path)
    if metadata["provenance"] != "recorded":
        raise ValueError("Синтетический артефакт допустим только в тестах")
    evidence = read_json(path / "evaluation.json")
    if (evidence.get("schema") != EVALUATION_SCHEMA
            or evidence.get("provenance") != "recorded"
            or evidence.get("model_version") != metadata["version"]
            or evidence.get("dataset_sha256") != metadata["dataset_sha256"]
            or evidence.get("split_sha256") != metadata["split_sha256"]
            or evidence.get("detector_test_comparable") is not True):
        raise ValueError("Артефакт не связан с независимой оценкой этого детектора")
    forecast = evidence["forecast"]
    scores = forecast["brier"]
    admitted = (metadata["has_forecast"] and forecast["status"] == "admitted"
                and valid_brier_scores(scores)
                and scores["model"] < min(scores["persistence"], scores["development_frequency"]))
    return ReplayAnalytics(read_pipelines(path), metadata, admitted, forecast.get("calibration_confirmed") is True)
