from datetime import datetime, timedelta, timezone
from pathlib import Path
from random import Random
from tempfile import TemporaryDirectory
import unittest

from floodwatch.analytics.data import SCHEMA, continuation_target, inspect_run, write_json
from floodwatch.analytics.experiment import evaluate
from floodwatch.analytics.inputs import FEATURE_NAMES
from floodwatch.analytics.report import MODEL_REPORT_SCHEMA, frozen_report
from floodwatch.analytics.simulate import FIXTURE_WINDOWS, write_fixture
from floodwatch.replay import RecordedRun, run_catalog


START = datetime(2026, 12, 1, tzinfo=timezone.utc)


def at(seconds):
    return START + timedelta(seconds=seconds)


class ValidationChecks(unittest.TestCase):
    def test_continuation_does_not_count_a_new_episode_in_the_horizon(self):
        run = RecordedRun(Path("/unused"), "fixture", "synthetic_test", at(0), at(50), ("one",))
        labels = {("one", at(30), at(35)): 1, ("one", at(35), at(40)): 1}
        episodes = {("one", "current"): [at(5), at(9)], ("one", "new"): [at(32), at(36)]}
        self.assertEqual(continuation_target(run, "one", at(7), labels, episodes), 0)
        self.assertIsNone(continuation_target(run, "one", at(4), labels, episodes))
        self.assertIsNone(continuation_target(run, "one", at(7), labels, {
            **episodes, ("one", "overlapping"): [at(3), at(12)],
        }))
        for event, expected in ((32, 1), (37, 0)):
            self.assertEqual(continuation_target(
                run, "one", at(7), labels, {("one", "current"): [at(5), at(9), at(event)]},
            ), expected)

    def test_offline_http_fixture_passes_the_shared_observation_contract(self):
        with TemporaryDirectory() as path:
            root = Path(path)
            write_fixture(root / "fixture", "fixture", START, Random(42), (10, 22))
            run = run_catalog(root)["fixture"]
            inventory, windows, episodes = inspect_run(run)
        self.assertEqual(run.origin, "synthetic_test")
        self.assertEqual(inventory["coverage"], {"complete": FIXTURE_WINDOWS})
        self.assertTrue(inventory["client_log_verified"])
        self.assertEqual(len(episodes), 1)
        self.assertEqual({row["traffic"] for row in windows}, {"background", "legitimate_surge", "http_flood"})
        self.assertTrue(all(row["forecast_x"] is None for row in windows[:11]))
        self.assertEqual({row["forecast_y"] for row in windows if row["forecast_x"] is not None}, {None, 0, 1})

    def test_recorded_baseline_counts_confirmed_benign_exposure_without_a_model(self):
        def window(offset, traffic, count):
            values = [0] * len(FEATURE_NAMES) if count is not None else None
            if values is not None:
                values[FEATURE_NAMES.index("request_count")] = count
                values[FEATURE_NAMES.index("unique_ips")] = int(count > 0)
            return {
                "run_id": "recorded-bg", "server_id": "one", "split": "test",
                "window_start": at(offset).isoformat(), "window_end": at(offset + 5).isoformat(),
                "decision_at": at(offset + 7).isoformat(),
                "coverage": "complete" if values is not None else "unknown",
                "detector_x": values, "detector_y": 0, "forecast_x": None, "forecast_y": None,
                "traffic": traffic,
            }

        dataset = {
            "schema": SCHEMA, "provenance": "recorded", "split_sha256": "test-only",
            "allocated_groups": {"train": [], "validation": [], "test": ["bg"]},
            "rows": [window(0, "background", 0), window(5, "legitimate_surge", 30),
                     window(10, "background", None)],
            "episodes": [], "inventory": [], "stub_status": {"status": "not_evaluated"},
        }
        with TemporaryDirectory() as path:
            root = Path(path)
            report = evaluate(dataset, root / "no_model")
            real = root / "real.json"
            write_json(real, report)
            published = frozen_report(real, None)
            with self.assertRaisesRegex(ValueError, "происхождение"):
                frozen_report(None, real)
        self.assertEqual(report["status"], "blocked")
        self.assertEqual(report["comparable_normal_only_test_hours"], 10 / 3600)
        self.assertEqual(report["normal_only_test_hours"], 15 / 3600)
        self.assertEqual(report["forecast"]["status"], "blocked")
        self.assertEqual(report["early_warning"]["status"], "not_evaluated")
        rule = report["detector"]["count_threshold"]
        self.assertEqual(rule["legitimate_surge_comparable_windows"], 1)
        self.assertEqual(rule["false_alert_legitimate_surge_episodes"], 1)
        self.assertEqual(report["map_window_count"], 2)
        self.assertEqual([point["baseline"] for point in report["map_points"]], ["normal", "alert"])
        self.assertEqual(len(published["version"]), 64)
        self.assertEqual(published["schema"], MODEL_REPORT_SCHEMA)
        self.assertEqual(published["recorded"]["experiment_status"], "baseline_only")
        self.assertIsNone(published["synthetic"])


if __name__ == "__main__":
    unittest.main()
