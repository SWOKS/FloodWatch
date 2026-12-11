from collections import Counter
from datetime import datetime
import json
from pathlib import Path
from shutil import copytree
from tempfile import TemporaryDirectory
import unittest

from floodwatch.replay import (
    DEFAULT_RUNS_DIR,
    MAX_THRESHOLD,
    baseline_decision,
    positive_threshold,
    replay_steps,
    run_catalog,
)
from floodwatch.report import run_report


COVERAGE = "run-2026-11-21-coverage-001"
SCENARIO = "run-2026-11-21-scenario-002"
FAILURE = "run-2026-11-21-coverage-failure-001"
PILOT = "lab-nginx-pilot"


def source_at(step, server=PILOT):
    return next(source for source in step["sources"] if source["server_id"] == server)


def observed_requests(run_path, server=PILOT):
    path = run_path / server / "access_observed.jsonl"
    with path.open(encoding="utf-8") as file:
        for line in file:
            observation = json.loads(line)
            event = json.loads(observation["raw_line"])
            if event.get("event_kind") != "log_probe":
                yield datetime.fromisoformat(event["event_at"]), datetime.fromisoformat(observation["observed_at"])


def write_jsonl(path, records):
    path.write_text("".join(json.dumps(record) + "\n" for record in records), encoding="utf-8")


class DemoChecks(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.runs = run_catalog(DEFAULT_RUNS_DIR)

    def test_discovery_keeps_completed_recordings_with_observations(self):
        self.assertTrue({COVERAGE, SCENARIO, FAILURE, "run-2026-11-11-combined-001"} <= self.runs.keys())
        for ignored in ("quiet-001", "run-2026-11-09-001", "run-2026-11-21-scenario-001"):
            self.assertNotIn(ignored, self.runs)

    def test_recorded_coverage_counts_half_open_boundary_and_complete_zero(self):
        run = self.runs[COVERAGE]
        steps = replay_steps(run.path, 30)
        outcomes = Counter((source["coverage"], source["decision"]) for step in steps for source in step["sources"])
        self.assertEqual(len(steps), 9)
        self.assertEqual(outcomes, {("complete", "normal"): 13, ("complete", "alert"): 3, ("partial", "unavailable"): 2})
        self.assertEqual(
            [source_at(step)["request_count"] for step in steps if source_at(step)["decision"] == "alert"],
            [40, 107, 73],
        )
        boundary = steps[2]
        start, end, cutoff = (datetime.fromisoformat(boundary[field]) for field in ("window_start", "window_end", "decision_at"))
        events = list(observed_requests(run.path))
        self.assertEqual(sum(start <= event < end and observation <= cutoff for event, observation in events), 40)
        self.assertEqual(sum(event == end and observation <= cutoff for event, observation in events), 20)
        self.assertEqual(source_at(steps[7])["request_count"], 0)
        self.assertEqual(source_at(steps[7])["decision"], "normal")

    def test_unknown_is_unavailable_even_for_high_counts_seen_before_cutoff(self):
        run = self.runs[SCENARIO]
        steps = replay_steps(run.path, 30)
        outcomes = Counter((source["coverage"], source["decision"]) for step in steps for source in step["sources"])
        self.assertEqual(outcomes, {("partial", "unavailable"): 2, ("unknown", "unavailable"): 12})
        self.assertEqual([source_at(step)["request_count"] for step in steps[2:5]], [53, 90, 50])
        events = list(observed_requests(run.path))
        for step, expected in ((steps[2], 53), (steps[3], 90)):
            start, end, cutoff = (datetime.fromisoformat(step[field]) for field in ("window_start", "window_end", "decision_at"))
            self.assertEqual(sum(start <= event < end for event, _ in events), expected + 12)
            self.assertEqual(sum(start <= event < end and seen <= cutoff for event, seen in events), expected)
        failure = replay_steps(self.runs[FAILURE].path, 30)
        self.assertTrue(any(source["request_count"] is None and source["decision"] == "unavailable"
                            for step in failure for source in step["sources"]))

    def test_future_observations_cannot_change_a_past_api_window(self):
        def at(second):
            return f"2026-11-21T10:00:{second:02d}+00:00"

        def observation(event_second, observed_second):
            record = {
                "server_id": PILOT, "event_at": at(event_second), "client_ip": "127.0.0.1",
                "method": "GET", "path": "/fixture", "status": 200, "body_bytes": 1, "request_time": 0.1,
            }
            return {"server_id": PILOT, "observed_at": at(observed_second), "raw_line": json.dumps(record)}

        with TemporaryDirectory() as directory:
            run_path = Path(directory)
            source_path = run_path / PILOT
            source_path.mkdir()
            (run_path / "run.json").write_text(json.dumps({
                "run_id": "synthetic-replay-check",
                "state": "complete",
                "started_at": at(0),
                "ended_at": at(17),
                "decision_delay_seconds": 2,
                "sources": [{"server_id": PILOT, "directory": PILOT}],
            }), encoding="utf-8")
            log = source_path / "access_observed.jsonl"
            known = [observation(0, 1), observation(4, 7), observation(5, 6)]
            write_jsonl(log, known)
            original = replay_steps(run_path, 1)
            write_jsonl(log, [*known, observation(3, 8), observation(6, 9)])
            with_future = replay_steps(run_path, 1)

        self.assertEqual(original[0]["decision_at"], at(7))
        self.assertEqual(source_at(original[0])["request_count"], 2)
        self.assertEqual(original[0], with_future[0])
        self.assertEqual(source_at(original[1])["request_count"], 1)
        self.assertEqual(source_at(with_future[1])["request_count"], 2)

    def test_threshold_configuration_and_cutoff(self):
        self.assertEqual(positive_threshold(str(MAX_THRESHOLD)), MAX_THRESHOLD)
        for value in (0, -1, True, 1.5, "", "1.5", str(MAX_THRESHOLD + 1)):
            with self.subTest(value=value), self.assertRaises(ValueError):
                positive_threshold(value)
        self.assertEqual(baseline_decision(29, "complete", 30), "normal")
        self.assertEqual(baseline_decision(30, "complete", 30), "alert")
        self.assertEqual(baseline_decision(30, "unknown", 30), "unavailable")
        self.assertEqual(baseline_decision(30, "partial", 30), "unavailable")
        cutoff = replay_steps(self.runs[COVERAGE].path, 107)
        self.assertEqual([source_at(step)["decision"] for step in cutoff[2:5]], ["normal", "alert", "normal"])

    def test_report_reads_labels_separately_from_decisions(self):
        with TemporaryDirectory() as directory:
            catalog = Path(directory)
            copied = copytree(self.runs[COVERAGE].path, catalog / COVERAGE)
            run = run_catalog(catalog)[COVERAGE]
            step_before = replay_steps(copied, 30)
            report_before = run_report(run, 30)
            label_file = copied / "scenario_labels.jsonl"
            labels = [json.loads(line) for line in label_file.read_text(encoding="utf-8").splitlines()]
            for label in labels:
                label["attack"] = 1 - label["attack"]
            write_jsonl(label_file, labels)
            self.assertEqual(step_before, replay_steps(copied, 30))
            report_after = run_report(run, 30)
            label_file.unlink()
            without_labels = run_report(run, 30)

        self.assertEqual(report_before["windows"], {
            "total": 18, "valid_client_label": 18, "missing_or_unusable_client_label": 0,
            "decision_unavailable": 2, "compared": 16,
        })
        self.assertEqual(report_before["comparison"]["alert_when_label_positive"], 3)
        self.assertEqual(report_after["comparison"]["alert_when_label_positive"], 0)
        self.assertEqual(report_after["comparison"]["alert_when_label_negative"], 3)
        self.assertEqual(without_labels["windows"]["missing_or_unusable_client_label"], 18)
        scenario_report = run_report(self.runs[SCENARIO], 30)
        self.assertEqual(scenario_report["windows"]["valid_client_label"], 14)
        self.assertEqual(scenario_report["windows"]["compared"], 0)


if __name__ == "__main__":
    unittest.main()
