from copy import deepcopy
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import shutil
from tempfile import TemporaryDirectory
import unittest

import joblib

from floodwatch.analytics.data import file_digest, jsonl, read_json, write_json
from floodwatch.analytics.experiment import REQUEST_COUNT
from floodwatch.analytics.inputs import InputHistory, WINDOW, utc
from floodwatch.analytics.offline_data import inventory, prepare, read_allocation, targets, validate_dataset
from floodwatch.analytics.offline_experiment import detector_decisions, evaluate, evaluate_slice, probabilities, train
from floodwatch.analytics.offline_fixture import DEFAULT_SEED, HOLDOUT, simulate
from floodwatch.analytics.simulate import SOURCE
from floodwatch.replay import feature_rows


def in_seconds(value):
    return timedelta(seconds=value)


def feature_inputs(run_path):
    history = InputHistory()
    return [{"decision_at": row["decision_at"], "detector_x": detector, "forecast_x": forecast}
            for row in feature_rows(run_path) for detector, forecast in [history.append(row)]]


class OfflineTargetsTest(unittest.TestCase):
    def setUp(self):
        self.base = datetime(2026, 1, 1, tzinfo=timezone.utc)
        self.t = self.base + in_seconds(67)
        self.labels = {(SOURCE, self.base + WINDOW * slot, self.base + WINDOW * (slot + 1)): 0
                       for slot in range(13, 20)}

    def test_onset_excludes_both_edges_and_handles_censoring(self):
        for offset in (0, 5, 6):
            with self.subTest(missing_intersecting_slot=offset):
                incomplete = {key: value for key, value in self.labels.items()
                              if key[1] != self.base + WINDOW * (13 + offset)}
                self.assertEqual(targets(incomplete, {}, SOURCE, self.t)[2:],
                                 (None, "onset_horizon_incomplete", None))
                self.assertEqual(targets(incomplete, {"known": [self.t + in_seconds(29)]}, SOURCE, self.t)[2:],
                                 (1, None, "known"))
        self.assertEqual(targets(self.labels, {"right": [self.t + in_seconds(30)]}, SOURCE, self.t)[2:],
                         (0, None, None))
        self.assertEqual(targets(self.labels, {"at_t": [self.t]}, SOURCE, self.t)[2:],
                         (None, "episode_already_active_at_decision", None))
        close_episodes = {"second": [self.t + in_seconds(25)], "first": [self.t + in_seconds(10)]}
        self.assertEqual(targets(self.labels, close_episodes, SOURCE, self.t)[2:], (1, None, "first"))

    def test_continuation_is_half_open_and_matches_only_the_active_episode(self):
        first = self.t - in_seconds(3)
        for offset, expected in ((25, 1), (29, 1), (30, 0)):
            with self.subTest(active_future_request=offset):
                episode = [first, self.t + in_seconds(offset)]
                self.assertEqual(targets(self.labels, {"active": episode}, SOURCE, self.t)[:2], (expected, None))
        nearby_new = {"active": [first, self.t + in_seconds(2)], "new": [self.t + in_seconds(26)]}
        self.assertEqual(targets(self.labels, nearby_new, SOURCE, self.t)[:2], (0, None))
        incomplete = {key: value for key, value in self.labels.items() if key[1] != self.base + in_seconds(95)}
        self.assertEqual(targets(incomplete, nearby_new, SOURCE, self.t)[:2],
                         (None, "continuation_horizon_incomplete"))


class OfflineExperimentTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        location = TemporaryDirectory()
        cls.addClassCleanup(location.cleanup)
        cls.root = Path(location.name)
        cls.fixture = cls.root / "fixture"
        simulate(cls.fixture, DEFAULT_SEED)
        cls.dataset = prepare(cls.fixture)
        cls.model = cls.root / "model"
        cls.metadata = train(cls.dataset, cls.model)
        cls.report = evaluate(cls.dataset, cls.model)

    def test_split_holdout_overlap_and_incomplete_windows(self):
        summary = inventory(self.dataset)
        allocations = summary["partitions"]
        assignments = {split: {row["group"] for row in part["runs"]} for split, part in allocations.items()}
        for left, right in (("train", "validation"), ("train", "test"), ("validation", "test")):
            self.assertTrue(assignments[left].isdisjoint(assignments[right]))
        for split in ("train", "validation"):
            self.assertTrue(set(HOLDOUT).isdisjoint(allocations[split]["families"]))
        self.assertTrue(set(HOLDOUT) <= set(allocations["test"]["families"]))
        for part in allocations.values():
            self.assertGreater(part["traffic_overlap"]["joint_pairs_shared_by_all_three"], 0)
            for task in part["tasks"].values():
                self.assertEqual(part["windows"], task["eligible"] + task["excluded"])
        self.assertTrue(any(row["coverage"] != "complete" and row["detector_x"] is None
                            for row in self.dataset["rows"]))
        self.assertTrue(any(row["coverage"] == "complete" and row["detector_x"][REQUEST_COUNT] == 0
                            for row in self.dataset["rows"]))

        mutated = {**self.dataset, "rows": [*self.dataset["rows"], self.dataset["rows"][0]]}
        with self.assertRaisesRegex(ValueError, "Повторные"):
            validate_dataset(mutated)
        split_path = self.fixture / "split.json"
        original = split_path.read_bytes()
        split = read_json(split_path)
        split["runs"][0]["split"] = "test"
        try:
            write_json(split_path, split)
            with self.assertRaisesRegex(ValueError, "зафиксированному назначению"):
                read_allocation(self.fixture)
        finally:
            split_path.write_bytes(original)

    def test_repeated_seed_and_request_legitimate_timestamps(self):
        same, different = self.root / "same", self.root / "different"
        simulate(same, DEFAULT_SEED)
        simulate(different, DEFAULT_SEED + 1)

        def tree_hashes(root):
            return {p.relative_to(root): file_digest(p) for p in root.rglob("*") if p.is_file()}

        self.assertEqual(tree_hashes(self.fixture), tree_hashes(same))
        self.assertEqual(file_digest(self.fixture / "split.json"), file_digest(different / "split.json"))
        example = Path("runs/offline-01") / "scenario_requests.jsonl"
        self.assertNotEqual(file_digest(self.fixture / example), file_digest(different / example))

        requests = {row["request_id"]: utc(row["requested_at"]) for row in jsonl(self.fixture / example)}
        events = [row for row in jsonl(self.fixture / example.parent / SOURCE / "access_observed.jsonl")
                  if json.loads(row["raw_line"])["event_kind"] == "http_request"]
        self.assertEqual(len(events), len(requests))
        for observed in events:
            event = json.loads(observed["raw_line"])
            start = requests[event["client_request_id"]]
            self.assertEqual(utc(event["event_at"]), start + in_seconds(event["request_time"]))
            self.assertLessEqual(utc(event["event_at"]), utc(observed["observed_at"]))

    def test_replay_and_models_are_invariant_to_future_http_replacement(self):
        original = self.fixture / "runs" / "offline-02"
        copy = self.root / "replace-future"
        shutil.copytree(original, copy)
        inputs = feature_inputs(original)
        prefix_size = 17
        cutoff = utc(inputs[prefix_size - 1]["decision_at"])
        self.assertIsNotNone(inputs[prefix_size - 1]["forecast_x"])
        path = copy / SOURCE / "access_observed.jsonl"
        records = list(jsonl(path))
        changed_count = 0
        for record in records:
            event = json.loads(record["raw_line"])
            if event["event_kind"] == "http_request" and utc(record["observed_at"]) > cutoff:
                event["status"] = 200 if event["status"] == 503 else 503
                if changed_count == 0:
                    # An event attributed to an earlier closed window is still future
                    # information when its observation was received after cutoff.
                    old_time = cutoff - in_seconds(4)
                    event_at = utc(event["event_at"])
                    event["event_at"] = old_time.replace(microsecond=event_at.microsecond).isoformat()
                replacement = json.dumps(event, separators=(",", ":"))
                self.assertEqual(len(replacement.encode()), len(record["raw_line"].encode()))
                record["raw_line"] = replacement
                changed_count += 1
        self.assertGreater(changed_count, 0)
        path.write_text("".join(json.dumps(record) + "\n" for record in records), encoding="utf-8")
        (path.parent / "access.jsonl").write_text("".join(row["raw_line"] + "\n" for row in records), encoding="utf-8")
        modified = feature_inputs(copy)
        self.assertEqual(inputs[:prefix_size], modified[:prefix_size])
        self.assertNotEqual(inputs[prefix_size:], modified[prefix_size:])

        models = joblib.load(self.model / "pipeline.joblib")
        for task, model in models.items():
            field = "detector_x" if task in ("logistic", "boosting") else "forecast_x"
            self.assertIsNotNone(model)
            self.assertEqual(probabilities(inputs, model, field)[:prefix_size],
                             probabilities(modified, model, field)[:prefix_size])

    def test_fitting_does_not_depend_on_test_outcomes(self):
        changed = deepcopy(self.dataset)
        for row in changed["rows"]:
            if row["split"] == "test":
                for field in ("detector_y", "forecast_y", "onset_y"):
                    if row[field] is not None:
                        row[field] = 1 - row[field]
        other_model = self.root / "other-model"
        other_metadata = train(changed, other_model)
        self.assertNotEqual(self.metadata["dataset_sha256"], other_metadata["dataset_sha256"])
        self.assertEqual(self.metadata["thresholds"], other_metadata["thresholds"])
        self.assertEqual(self.metadata["pipeline_sha256"], other_metadata["pipeline_sha256"])
        with self.assertRaisesRegex(ValueError, "замороженного эксперимента"):
            evaluate(changed, self.model)

    def test_unknown_detector_label_does_not_split_an_issued_alarm(self):
        rows = [dict(row) for row in self.dataset["rows"] if row["run_id"] == "offline-02"][:3]
        for row, label in zip(rows, (0, None, 0), strict=True):
            row["detector_y"] = label
            row["detector_x"] = list(row["detector_x"])
            row["detector_x"][REQUEST_COUNT] = 30
        models = joblib.load(self.model / "pipeline.joblib")
        metadata = {**self.metadata, "thresholds": {"logistic": 0.0, "boosting": 0.0}}
        report = evaluate_slice(rows, [], models, metadata)
        for method, result in report["detector"].items():
            with self.subTest(method=method):
                self.assertEqual(result["compared_windows"], 2)
                self.assertEqual(result["available_windows"], 3)
                self.assertEqual(result["false_alert_episodes"], 1)

    def test_three_reports_use_the_declared_common_cohorts(self):
        report = self.report
        self.assertEqual(report["provenance"], "synthetic_test")
        self.assertFalse(report["independent_quality_confirmed"])
        test = report["test"]
        self.assertEqual(set(test["detector"]), {"count_threshold", "logistic", "boosting"})
        self.assertEqual(len({stats["compared_windows"] for stats in test["detector"].values()}), 1)
        self.assertEqual(report["thresholds"]["count_threshold"], 30)
        continuation = test["continuation"]
        self.assertEqual(continuation["status"], "evaluated")
        self.assertAlmostEqual(continuation["brier"]["persistence"],
                               continuation["negative_targets"] / continuation["common_target_windows"])
        onset = test["early_warning"]
        self.assertEqual(onset["status"], "evaluated")
        self.assertAlmostEqual(onset["false_warnings_per_evaluable_source_hour"],
                               onset["false_warning_windows"] / (onset["decisions_with_known_outcome"] * 5 / 3600))
        self.assertEqual(onset["issued_warning_windows"], sum(onset[name] for name in (
            "true_warning_windows", "false_warning_windows", "censored_warning_windows",
        )))
        for item in onset["episode_details"]:
            if item["lead_seconds"] is not None:
                self.assertGreater(item["lead_seconds"], 0)
                self.assertLess(item["lead_seconds"], 30)

        model = joblib.load(self.model / "pipeline.joblib")["logistic"]
        due = [row for row in self.dataset["rows"] if row["split"] == "test"]
        decisions = detector_decisions(due, model, report["thresholds"]["logistic"])
        self.assertEqual(continuation["detector_alert_windows"], decisions.count("alert"))


if __name__ == "__main__":
    unittest.main()
