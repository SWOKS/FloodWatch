import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from floodwatch.analytics.data import write_json
from floodwatch.analytics.report import (
    MODEL_REPORT_SCHEMA, OFFLINE_REPORT_SCHEMA, VALIDATION_REPORT_SCHEMA, compose_report,
)
from floodwatch.api import API, create_app


def inputs():
    legacy = {"schema": MODEL_REPORT_SCHEMA, "version": "legacy", "recorded": None, "synthetic": None}
    test_slice = {
        "detector": {"count_threshold": {"episodes": []}, "logistic": {"episodes": []}},
        "continuation": {"brier": {}},
        "early_warning": {"lead_seconds": None},
    }
    offline = {
        "schema": OFFLINE_REPORT_SCHEMA, "model_version": "offline", "seed": 20261202,
        "provenance": "synthetic_test", "independent_quality_confirmed": False, "split_sha256": "split",
        "holdout_families": ["heldout"], "thresholds": {"count_threshold": 30},
        "test": test_slice, "holdout_test": test_slice,
    }
    inventory = {
        "provenance": "synthetic_test", "status": "prepared", "seed": offline["seed"],
        "split_sha256": offline["split_sha256"], "holdout_families": ["heldout"],
        "partitions": {part: {"runs": []} for part in ("train", "validation", "test")},
    }
    windows = {
        "duration_seconds": 5, "verified_requests": 36, "observed_windows": 1, "coverage": {"complete": 1},
        "missing_request_count_windows": 0, "labelled_comparable_windows": 1,
        "comparable_exposure_hours": 5 / 3600, "classes": {"legitimate_surge": 1},
        "minimum_requests": 36, "maximum_requests": 36, "at_or_above_threshold_by_coverage": {"complete": 1},
        "false_alert_windows": 1, "false_alert_series": 1, "false_alert_series_per_hour": 720,
    }
    recordings = {
        "threshold": 30, "pilot_group": "local-pilot",
        "runs": {
            name: {"run_id": f"pilot-{name}", "directory": "/private", "manifest_complete": True, **windows}
            for name in ("pauses", "mixed", "peaks")
        },
    }
    recordings["runs"]["pauses"]["example"] = {
        "run_id": "pilot-pauses", "server_id": "source", "label": "legitimate_surge", "threshold_decision": "alert",
        "features": {"request_count": 36, "unique_ips": 1},
        "window_start": "2026-12-02T18:46:25+00:00", "window_end": "2026-12-02T18:46:30+00:00",
        "decision_at": "2026-12-02T18:46:32+00:00",
    }
    return legacy, offline, inventory, recordings


class ModelReportTests(unittest.TestCase):
    def documents(self, root, documents):
        paths = []
        for index, document in enumerate(documents):
            path = root / f"{index}.json"
            write_json(path, document)
            paths.append(path)
        return paths

    def request(self, root, path):
        # The report handler reads a frozen file and needs no PostgreSQL connection.
        app = create_app(root, 30, model_report=path)
        route = next(route for route in app.routes if route.path == f"{API}/model-report")
        result = route.endpoint()
        return json.loads(result.body) if hasattr(result, "body") else result

    def test_api_serves_all_three_schema_versions_without_changing_original_payloads(self):
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            legacy, offline, inventory, recordings = inputs()
            legacy_path, offline_path, *rest = self.documents(root, (legacy, offline, inventory, recordings))
            combined = compose_report(legacy_path, offline_path, *rest)
            self.assertEqual(combined["schema"], VALIDATION_REPORT_SCHEMA)
            self.assertEqual(combined["legacy"], legacy)
            self.assertEqual(combined["offline"], offline)
            self.assertEqual(combined["pilot"]["group"], "local-pilot")
            self.assertEqual(combined["pilot"]["example"]["features"]["request_count"], 36)
            self.assertNotIn("/private", json.dumps(combined))
            combined_path = root / "combined.json"
            write_json(combined_path, combined)
            self.assertEqual(self.request(root, legacy_path), legacy)
            self.assertEqual(self.request(root, offline_path), offline)
            self.assertEqual(self.request(root, combined_path), combined)

    def test_unavailable_unknown_and_malformed_new_schema(self):
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            _, offline, _, _ = inputs()
            offline["test"] = {}
            with self.assertLogs("floodwatch.api", level="WARNING"):
                for path in self.documents(root, ({**offline}, {"schema": "unknown"}, [])):
                    self.assertEqual(self.request(root, path)["status"], "unavailable")
            self.assertEqual(self.request(root, None)["status"], "unavailable")

    def test_publisher_rejects_mismatched_inventory_unfinished_runs_and_promoted_offline(self):
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            legacy, offline, inventory, recordings = inputs()
            cases = (
                (legacy, offline, {**inventory, "split_sha256": "wrong"}, recordings),
                (legacy, {**offline, "independent_quality_confirmed": True}, inventory, recordings),
            )
            for documents in cases:
                with self.assertRaises(ValueError):
                    compose_report(*self.documents(root, documents))
            recordings["runs"]["mixed"]["manifest_complete"] = False
            with self.assertRaises(ValueError):
                compose_report(*self.documents(root, (legacy, offline, inventory, recordings)))
