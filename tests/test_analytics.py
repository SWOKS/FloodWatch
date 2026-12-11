"""Synthetic inputs exercise the code without serving as quality evidence."""

from copy import deepcopy
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
from shutil import copytree
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from floodwatch.analytics.data import SCHEMA, forecast_target, prepare, split_entries, write_json
from floodwatch.analytics.experiment import detector_metrics, evaluate, metadata_for, read_pipelines, train
from floodwatch.analytics.inputs import FEATURE_NAMES, FEATURE_SCHEMA, InputHistory
from floodwatch.analytics.runtime import BLOCKED, ReplayAnalytics, load_analytics, status
from floodwatch.replay import DEFAULT_RUNS_DIR, RecordedRun, replay_steps, run_catalog


BASE = datetime(2026, 12, 1, tzinfo=timezone.utc)
FUNCTIONAL = "run-2026-11-21-coverage-001"
HISTORICAL_RUNS = (
    "history-60s-001", "manual-001", "quiet-001", "run-2026-11-09-001",
    "run-2026-11-10-failure-001", "run-2026-11-11-combined-001", FUNCTIONAL,
    "run-2026-11-21-coverage-failure-001", "run-2026-11-21-scenario-001",
    "run-2026-11-21-scenario-002", "slow-pilot-001", "two-sources-001",
)


def at(offset):
    return BASE + timedelta(seconds=offset)


def row(index, count, coverage="complete"):
    return {
        "feature_schema": FEATURE_SCHEMA,
        "run_id": "synthetic-technical-test", "server_id": "fixture",
        "window_start": at(index * 5).isoformat(),
        "window_end": at((index + 1) * 5).isoformat(),
        "decision_at": at((index + 1) * 5 + 2).isoformat(),
        "data_quality": {"log_coverage": coverage},
        "features": {name: count if name == "request_count" else 0 for name in FEATURE_NAMES},
    }


def synthetic_dataset():
    result = {
        "schema": SCHEMA, "provenance": "synthetic_test", "split_sha256": "synthetic-test-split",
        "allocated_groups": {"train": ["train-a"], "validation": ["validation-a"], "test": ["test-a", "test-b"]},
        "rows": [], "episodes": [], "stub_status": {"status": "not_evaluated"}, "inventory": [],
    }
    for partition, groups in result["allocated_groups"].items():
        for group in groups:
            result["inventory"].append({"run_id": group, "group": group})
            history = InputHistory()
            episode_start = None
            for index in range(24):
                positive = int(index >= 12)
                count = 50 + index % 2 if positive else index % 2
                current = row(index, count)
                current["run_id"] = group
                detector, forecast = history.append(current)
                future = index % 2 if forecast is not None else None
                result["rows"].append({
                    **{key: current[key] for key in ("run_id", "server_id", "window_start", "window_end", "decision_at")},
                    "coverage": "complete", "split": partition,
                    "detector_x": detector, "detector_y": positive, "forecast_x": forecast, "forecast_y": future,
                })
                if positive and episode_start is None:
                    episode_start = at(index * 5 + 1)
            result["episodes"].append({
                "run_id": group, "server_id": "fixture", "episode_id": f"{group}-synthetic",
                "started_at": episode_start.isoformat(), "last_sent_at": at(118).isoformat(),
                "split": partition, "requests": 12,
            })
    return result


class AnalyticalChecks(unittest.TestCase):
    def test_inventory_and_real_blocked_report(self):
        # New live runs are legitimate, so isolate the frozen v1 archive cohort.
        with TemporaryDirectory() as path:
            for name in HISTORICAL_RUNS:
                copytree(DEFAULT_RUNS_DIR / name, Path(path) / name)
            dataset = prepare(Path(path), None)
        inventory = {item["run_id"]: item for item in dataset["inventory"]}
        self.assertEqual((dataset["runs_found"], dataset["replay_runs"]), (12, 4))
        self.assertEqual(inventory[FUNCTIONAL]["coverage"], {"complete": 16, "partial": 2})
        self.assertEqual(inventory[FUNCTIONAL]["detector_comparable"], 16)
        self.assertEqual(inventory[FUNCTIONAL]["positive_episodes"], 1)
        self.assertEqual(inventory[FUNCTIONAL]["longest_complete_history_capped_at_12"], 8)
        self.assertEqual(dataset["rows"], [])
        with TemporaryDirectory() as path:
            artifact = Path(path) / "model"
            self.assertEqual(train(dataset, artifact)["status"], "blocked")
            self.assertFalse(artifact.exists())
            report = evaluate(dataset, artifact)
        self.assertEqual(report["normal_only_test_hours"], 0)
        self.assertEqual(report["comparable_normal_only_test_hours"], 0)
        self.assertEqual(report["forecast"]["status"], "blocked")
        self.assertIsNone(report["forecast"]["brier"]["model"])

    def test_split_rejects_cross_partitions_and_functional_rows(self):
        with TemporaryDirectory() as path:
            path = Path(path) / "split.json"
            entry = {"run_id": "a", "group": "shared", "split": "train"}
            write_json(path, {"runs": [entry, {**entry, "run_id": "b", "split": "test"}]})
            with self.assertRaisesRegex(ValueError, "Связанная группа"):
                split_entries(path)
            write_json(path, {"runs": [{**entry, "run_id": FUNCTIONAL}]})
            with self.assertRaisesRegex(ValueError, "функциональный прогон"):
                split_entries(path)

    def test_end_exclusive_horizon_uses_unaligned_client_starts(self):
        run = RecordedRun(Path("/unused"), "synthetic", "synthetic_test", at(0), at(43), ("test",))
        # Decision 7 makes the target [32,37); both aligned label cells are required.
        labels = {("test", at(30), at(35)): 1, ("test", at(35), at(40)): 1}
        self.assertEqual(forecast_target(run, "test", at(7), labels, {"test": [at(31), at(37)]}), 0)
        self.assertEqual(forecast_target(run, "test", at(7), labels, {"test": [at(32), at(36)]}), 1)
        self.assertIsNone(forecast_target(run, "test", at(7), dict(list(labels.items())[:1]), {"test": [at(32)]}))
        self.assertIsNone(forecast_target(run, "test", at(20), labels, {"test": []}))

    def test_history_warmup_confirmed_zero_unknown_and_gap(self):
        history = InputHistory()
        detector, forecast = history.append(row(0, 0))
        self.assertEqual(detector[0], 0)
        self.assertIsNone(forecast)
        for index in range(1, 11):
            self.assertIsNone(history.append(row(index, index))[1])
        self.assertEqual(history.append(row(11, 11))[1][::4], list(range(12)))
        self.assertEqual(history.append(row(12, 800, "unknown")), (None, None))
        self.assertIsNone(history.append(row(13, 30))[1])
        self.assertIsNone(history.append(row(15, 30))[1])

    def test_both_pipelines_reload_and_test_does_not_change_fitting(self):
        dataset = synthetic_dataset()
        modified_test = deepcopy(dataset)
        for item in modified_test["rows"]:
            if item["split"] == "test":
                item["detector_y"] = 1 - item["detector_y"]
        with TemporaryDirectory() as path:
            path = Path(path)
            training = train(dataset, path / "first")
            other = train(modified_test, path / "second")
            self.assertEqual(training["status"], "trained")
            self.assertTrue(training["forecast_trained"])
            self.assertEqual(training["detector_threshold"], other["detector_threshold"])
            one, two = (read_pipelines(path / name) for name in ("first", "second"))
            for task in ("detector", "forecast"):
                self.assertEqual(one[task].named_steps["model"].coef_.tolist(),
                                 two[task].named_steps["model"].coef_.tolist())
            report = evaluate(dataset, path / "first")
            self.assertFalse(report["independent_quality_confirmed"])
            self.assertEqual(report["forecast"]["status"], "blocked")
            self.assertGreater(report["forecast"]["positive_targets"], 0)
            self.assertGreater(report["forecast"]["negative_targets"], 0)
            self.assertIsNotNone(report["forecast"]["average_precision"])
            for score in report["forecast"]["brier"].values():
                self.assertIsNotNone(score)
            self.assertGreater(report["detector"]["logistic"]["detected_episodes"], 0)
            with self.assertRaisesRegex(ValueError, "Синтетический"):
                load_analytics(path / "first")
            with self.assertRaisesRegex(ValueError, "замороженного"):
                evaluate(modified_test, path / "first")

            runtime = ReplayAnalytics(one, metadata_for(path / "first"), True)
            first, second = runtime.new_assessor(), runtime.new_assessor()
            for index in range(11):
                self.assertEqual(first(row(index, 50)), second(row(index, 50)))
            left, right = first(row(11, 50)), second(row(11, 50))
            first(row(12, 500))
            second(row(12, 1))
            self.assertEqual(left, right)
            self.assertEqual(left["decision"], "alert")
            self.assertEqual(left["forecast"]["window_start"], at(87).isoformat())
            self.assertEqual(right["forecast"]["window_end"], at(92).isoformat())
            self.assertEqual(second(row(13, 500, "partial"))["decision"], "unavailable")

    def test_quality_requires_comparable_normal_only_exposure(self):
        dataset = synthetic_dataset()
        # Exercise the recorded gate with a private synthetic fixture.
        dataset["provenance"] = "recorded"
        run = "normal-coverage-test"
        dataset["allocated_groups"]["test"].append(run)
        dataset["inventory"].append({"run_id": run, "group": run})
        for index in range(2160):
            window = {field: row(index, 0)[field]
                      for field in ("window_start", "window_end", "decision_at")}
            sample = {
                **window, "run_id": run, "server_id": "first", "split": "test",
                "coverage": "complete" if index == 0 else "unknown",
                "detector_x": [0] * len(FEATURE_NAMES) if index == 0 else None,
                "detector_y": 0, "forecast_x": None, "forecast_y": None,
            }
            dataset["rows"].append(sample)
            if index == 0:
                dataset["rows"].append({**sample, "server_id": "parallel"})
        with TemporaryDirectory() as path:
            artifact = Path(path) / "model"
            train(dataset, artifact)
            report = evaluate(dataset, artifact)
            self.assertEqual(report["normal_only_test_hours"], 3)
            self.assertAlmostEqual(report["comparable_normal_only_test_hours"], 5 / 3600)
            self.assertFalse(report["independent_quality_confirmed"])
            self.assertIn("доступным решением", " ".join(report["reasons"]))

    def test_alert_episode_started_before_attack_counts_as_false(self):
        sample = synthetic_dataset()
        windows = [row for row in sample["rows"] if row["run_id"] == "test-a"]
        episodes = [item for item in sample["episodes"] if item["run_id"] == "test-a"]
        decisions = ["normal"] * 11 + ["alert"] * 3 + ["normal"] * 10
        result = detector_metrics(windows, decisions, episodes)
        self.assertEqual(result["false_alert_episodes"], 1)
        self.assertEqual(result["detected_episodes"], 0)
        self.assertEqual(result["normal_exposure_source_hours"], 60 / 3600)

    def test_replay_assessor_uses_feature_rows_even_without_client_files(self):
        run = run_catalog(DEFAULT_RUNS_DIR)[FUNCTIONAL]
        source_rows = []
        def assess(value):
            source_rows.append(value)
            return {"model_version": "synthetic-testing-adapter"}

        with patch("floodwatch.analytics.data.load_targets", side_effect=AssertionError("online labels")):
            enriched = replay_steps(run.path, 30, assess)
            baseline = replay_steps(run.path, 30)
        for step in enriched:
            for source in step["sources"]:
                self.assertEqual(source.pop("analytics")["model_version"], "synthetic-testing-adapter")
        self.assertEqual(enriched, baseline)
        self.assertEqual(len(source_rows), 18)
        self.assertEqual(status()["forecast_status"], BLOCKED)


if __name__ == "__main__":
    unittest.main()
