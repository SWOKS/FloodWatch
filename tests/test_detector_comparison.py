from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from fastapi.testclient import TestClient
import joblib
from sklearn.linear_model import LogisticRegression

from floodwatch.analytics.data import digest, file_digest, write_json
from floodwatch.analytics.detector_runtime import load_detector
from floodwatch.analytics.experiment import current_schema, versions
from floodwatch.analytics.inputs import FEATURE_SCHEMA
from floodwatch.api import API, create_app
from floodwatch.store import alert_model_version


class DetectorComparisonTest(unittest.TestCase):
    def make_bundle(self, directory):
        features = current_schema()["detector"]
        model = LogisticRegression().fit([[0] * len(features), [1] * len(features)], [0, 1])
        bundle = directory / "pipeline.joblib"
        joblib.dump({"logistic": model}, bundle)
        metadata = {
            "schema": "floodwatch_detector_bundle_v1",
            "selected": "logistic",
            "features": features,
            "versions": versions(),
            "models": {"logistic": {"cutoff": 0.01}},
            "provenance": "synthetic_test",
            "pipeline_sha256": file_digest(bundle),
        }
        version = digest(metadata)
        frozen = directory / "frozen.json"
        write_json(frozen, {**metadata, "version": version})
        report = {
            "schema": "floodwatch_detector_comparison_v1",
            "model_version": version,
            "frozen_sha256": file_digest(frozen),
            "partitions": {},
            "admission": {"status": "comparison", "reason": "Нет реального положительного теста"},
            "cohorts": {"real_normal": {}, "real_flood": {}},
        }
        write_json(directory / "report.json", report)
        return report

    def row(self, coverage):
        return {
            "feature_schema": FEATURE_SCHEMA,
            "window_start": "2026-12-01T10:00:00+00:00",
            "window_end": "2026-12-01T10:00:05+00:00",
            "decision_at": "2026-12-01T10:00:07+00:00",
            "run_id": "test-run",
            "server_id": "test-server",
            "data_quality": {"log_coverage": coverage},
            "features": {key: 1 for key in current_schema()["detector"]},
        }

    def test_comparison_predicts_but_issues_no_model_alert_with_unverified_evidence(self):
        with TemporaryDirectory() as root:
            directory = Path(root)
            self.make_bundle(directory)
            detector = load_detector(directory, "alerts")
            self.assertEqual(detector.status()["detector_mode"], "comparison")
            complete = detector.new_assessor()(self.row("complete"))
            self.assertEqual(complete["decision"], "alert")
            self.assertIsNone(alert_model_version({"analytics": complete}))
            for coverage in ("partial", "unknown"):
                unavailable = detector.new_assessor()(self.row(coverage))
                self.assertEqual(unavailable["decision"], "unavailable")
                self.assertIsNone(unavailable["detector_score"])

    def test_api_publishes_only_matching_bundle_and_falls_back_on_tamper(self):
        with TemporaryDirectory() as root:
            directory = Path(root)
            report = self.make_bundle(directory)
            client = TestClient(create_app(directory, 30, detector_artifact=directory))
            self.assertEqual(client.get(API + "/detector-comparison").json()["model_version"], report["model_version"])
            self.assertEqual(client.get(API + "/analytics").json()["detector_mode"], "comparison")
            write_json(directory / "report.json", {**report, "frozen_sha256": "wrong"})
            with self.assertLogs("floodwatch.api", level="ERROR"):
                client = TestClient(create_app(directory, 30, detector_artifact=directory))
            self.assertEqual(client.get(API + "/detector-comparison").json()["status"], "unavailable")
            self.assertEqual(client.get(API + "/analytics").json()["detector_method"], "Пороговое правило")

    def test_alert_mode_requires_opt_in_and_matching_real_metrics(self):
        with TemporaryDirectory() as root:
            directory = Path(root)
            report = self.make_bundle(directory)
            report["admission"] = {
                "status": "eligible", "real_test_verified": True,
                "independent_positive_groups": 3, "normal_hours": 3,
                "long_episode_count": 10, "detected_in_10": 8, "false_series": 3,
            }
            normal = {"normal_exposure_source_hours": 3, "false_alert_episodes": 3}
            flood = {"long_episode_count": 10, "long_detected_within_10_seconds": 8}
            report["cohorts"]["real_normal"] = {"status": "evaluated", "metrics": {"logistic": normal}}
            report["cohorts"]["real_flood"] = {"status": "evaluated", "metrics": {"logistic": flood}}
            write_json(directory / "report.json", report)
            self.assertEqual(load_detector(directory, "comparison").mode, "comparison")
            active = load_detector(directory, "alerts")
            self.assertEqual(active.status()["detector_mode"], "alerts")
            assessment = active.new_assessor()(self.row("complete"))
            self.assertEqual(alert_model_version({"analytics": assessment}), active.version)
            unavailable = active.new_assessor()(self.row("partial"))
            self.assertIsNone(alert_model_version({"analytics": unavailable}))
            normal["false_alert_episodes"] = 4
            write_json(directory / "report.json", report)
            self.assertEqual(load_detector(directory, "alerts").mode, "comparison")
