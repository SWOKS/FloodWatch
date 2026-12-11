"""Synthetic regression fixtures; these are not training traffic or labels."""
import copy
import io
import json
import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from contextlib import redirect_stdout

from floodwatch.core.feature_export import feature_rows
from floodwatch.core.coverage import PROFILE, config_digest, nginx_config, valid_profile
from floodwatch.core.access_log import collect_access_once
from floodwatch.core.windows import build_window_stats, parse_log_line
from floodwatch.core.timeline import replay_frames, print_replay_frame
from floodwatch.core.features import build_window_features


class CoverageChecks(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory(prefix="floodwatch-coverage-")
        self.addCleanup(self.temporary.cleanup)
        self.run = Path(self.temporary.name)
        self.directory = self.run / "first"
        self.directory.mkdir()
        self.profile = {
            "name": PROFILE, "verified_at": self.time(0),
            "config_sha256": config_digest("first"),
        }
        self.source = {"server_id": "first", "directory": "first", "coverage_profile": self.profile}
        self.manifest = {
            "run_id": "synthetic-coverage-check", "origin": "synthetic_functional_test",
            "started_at": self.time(0.2), "ended_at": self.time(17.5),
            "decision_delay_seconds": 2, "sources": [self.source],
        }
        (self.run / "run.json").write_text(json.dumps(self.manifest))
        (self.directory / "nginx-main.conf").write_text(nginx_config("first"))
        self.records = []
        self.probes = []
        for second in (4, 6, 7, 9, 10, 14, 15):
            event = {
                "server_id": "first", "event_at": self.time(second),
                "method": "GET", "client_ip": "127.0.0.1", "status": 200,
                "path": "/business", "body_bytes": 30, "request_time": 0.1,
                "source_pid": "2", "source_generation": "synthetic-generation-a",
                "event_kind": "http_request",
            }
            if second != 7:
                event.update(event_kind="log_probe", path="/_floodwatch_probe", status=204, probe_id=f"synthetic-{second}")
                self.probes.append({
                    "server_id": "first", "probe_id": event["probe_id"], "ok": True,
                    "attempted_at": self.time(second + 0.1), "observed_at": self.time(second + 0.2),
                })
            self.records.append({
                "server_id": "first", "observed_at": self.time(second + 0.5),
                "raw_line": json.dumps(event), "file_id": [1, 2],
            })
        self.reposition()
        self.checks = [{
            "server_id": "first", "observed_at": self.time(second + 0.6),
            "ok": True, "error": None, "lines_read": 1, "file_id": [1, 2],
            "identity_ok": True, "partial_line": False,
        } for second in (4, 6, 7, 9, 10, 14, 15)]
        self.producer = [{
            **check, "lines_read": 0, "file_id": [3, 4], "offset_start": 0, "offset_end": 0,
        } for check in self.checks]
        self.flush()

    def time(self, second):
        return f"2026-11-21T10:00:{second:09.6f}+00:00"

    def reposition(self):
        cursor = 0
        for record in self.records:
            record["offset_start"] = cursor
            cursor += len((record["raw_line"] + "\n").encode())
            record["offset_end"] = cursor

    def write(self, filename, records):
        (self.directory / filename).write_text("".join(json.dumps(record) + "\n" for record in records))

    def flush(self):
        self.write("access_observed.jsonl", self.records)
        self.write("log_probes.jsonl", self.probes)
        self.write("access_reader_status.jsonl", self.checks)
        self.write("producer_reader_status.jsonl", self.producer)
        self.write("status.jsonl", [])

    def window(self):
        self.flush()
        return list(feature_rows(self.run))[1]

    def assert_incomplete(self, issue):
        row = self.window()
        self.assertNotEqual(row["data_quality"]["log_coverage"], "complete")
        self.assertIn(issue, row["data_quality"]["issues"])
        return row

    def test_causal_complete_window_and_two_second_delay(self):
        row = self.window()
        self.assertEqual(row["data_quality"]["log_coverage"], "complete")
        self.assertEqual(row["data_quality"]["issues"], [])
        self.assertEqual(datetime.fromisoformat(row["window_end"]), datetime.fromisoformat(self.time(10)))
        self.assertEqual(datetime.fromisoformat(row["decision_at"]), datetime.fromisoformat(self.time(12)))
        self.assertEqual(row["features"]["request_count"], 1)
        self.assertLessEqual(row["data_quality"]["coverage_evidence"]["end_probe_received_at"], row["decision_at"])

    def test_confirmed_empty_window_gets_zero_and_no_probe_features(self):
        self.records = [record for record in self.records if json.loads(record["raw_line"])["event_kind"] == "log_probe"]
        self.reposition()
        row = self.window()
        self.assertEqual(row["data_quality"]["log_coverage"], "complete")
        self.assertEqual(row["observed_request_count"], 0)
        self.assertTrue(all(value == 0 for value in row["features"].values()))
        # The shared feature kernel also excludes probes outside the report path.
        events = [{**parse_log_line(record["raw_line"]), "observed_at": datetime.fromisoformat(record["observed_at"])} for record in self.records]
        self.assertEqual(build_window_stats(events), {})
        features = build_window_features(events, "first", datetime.fromisoformat(self.time(5)), datetime.fromisoformat(self.time(12)), "complete")
        self.assertTrue(all(value == 0 for value in features.values()))

    def test_late_confirmation_cannot_change_earlier_decision(self):
        original = copy.deepcopy(self.window())
        for record in self.records:
            if json.loads(record["raw_line"]).get("probe_id") == "synthetic-10":
                record["observed_at"] = self.time(13)
        row = self.assert_incomplete("window_not_bracketed_by_received_probes")
        self.assertIsNone(row["data_quality"]["coverage_evidence"])
        self.assertEqual(original["features"], row["features"])
        # Future records may even be malformed: their payload is not used early.
        self.records.append({"server_id": "first", "observed_at": self.time(13), "raw_line": "broken"})
        self.assertEqual(self.window(), row)

    def test_successful_http_without_received_marker_is_not_enough(self):
        self.records = [record for record in self.records if json.loads(record["raw_line"]).get("probe_id") != "synthetic-10"]
        self.assert_incomplete("window_not_bracketed_by_received_probes")

    def test_read_error_and_incomplete_line_prevent_completion(self):
        for change in ({"ok": False, "error": "synthetic failure"}, {"partial_line": True}, {"identity_ok": False}):
            with self.subTest(change=change):
                original = dict(self.checks[2])
                self.checks[2].update(change)
                self.assert_incomplete("read_gap_or_incomplete_line")
                self.checks[2] = original

    def test_failed_probe_is_not_treated_as_healthy_empty_source(self):
        self.probes[1]["ok"] = False
        self.assert_incomplete("log_probe_failed_between_fences")

    def test_write_error_or_missing_error_journal_prevents_completion(self):
        self.producer[4]["offset_end"] = 50
        self.assert_incomplete("nginx_reported_errors")
        self.producer = []
        self.assert_incomplete("producer_error_journal_not_bracketed")

    def test_missing_or_duplicate_bytes_and_malformed_line_are_not_silenced(self):
        original = copy.deepcopy(self.records)
        self.records.pop(2)
        self.assert_incomplete("noncontinuous_log_positions")
        self.records = copy.deepcopy(original)
        self.records.insert(2, copy.deepcopy(self.records[1]))
        self.assert_incomplete("noncontinuous_log_positions")
        self.records = copy.deepcopy(original)
        self.records[2]["raw_line"] = "{synthetic broken JSON}"
        self.reposition()
        self.assert_incomplete("unparsed_log_line_between_probes")

    def test_restart_and_rotation_are_not_hidden_by_identical_worker_pid(self):
        original = copy.deepcopy(self.records)
        event = json.loads(self.records[4]["raw_line"])
        event["source_generation"] = "synthetic-new-container-start"
        self.records[4]["raw_line"] = json.dumps(event)
        self.reposition()
        self.assert_incomplete("log_file_or_worker_changed")
        self.records = original
        self.records[4]["file_id"] = [1, 3]
        self.assert_incomplete("log_file_or_worker_changed")

    def test_unaudited_multi_worker_profile_stays_unknown(self):
        path = self.directory / "nginx-main.conf"
        path.write_text(path.read_text().replace("worker_processes 1", "worker_processes 2"))
        self.assertIsNone(valid_profile(self.source, self.directory))
        self.assert_incomplete("end_to_end_log_coverage_unconfirmed")

    def test_past_error_does_not_poison_all_future_windows(self):
        self.probes[1]["ok"] = False
        self.flush()
        rows = list(feature_rows(self.run))
        self.assertNotEqual(rows[1]["data_quality"]["log_coverage"], "complete")
        self.assertEqual(rows[2]["data_quality"]["log_coverage"], "complete")

    def test_replay_and_export_share_quality_including_staleness(self):
        for max_age in (5, 0.5):
            with self.subTest(max_age=max_age):
                frames = list(replay_frames(self.run, max_age))
                rows = list(feature_rows(self.run, max_age))
                for frame, row in zip(frames, rows):
                    self.assertEqual(frame["window_quality"]["first"][1], row["data_quality"])
                if max_age == 0.5:
                    self.assertIn("last_read_stale", rows[1]["data_quality"]["issues"])
                    output = io.StringIO()
                    with redirect_stdout(output):
                        print_replay_frame(frames[1])
                    self.assertIn("полнота журнала неизвестна", output.getvalue())


class ReaderPositionChecks(unittest.TestCase):
    def test_partial_record_is_not_consumed_and_replaced_file_is_detected(self):
        with tempfile.TemporaryDirectory(prefix="floodwatch-reader-position-") as temporary:
            root = Path(temporary)
            source, output, status = (root / name for name in ("source", "output", "status"))
            source.write_text('first\npart')
            with source.open() as input_file, output.open("w") as output_file:
                self.assertTrue(collect_access_once("first", input_file, output_file, status, audit=True))
                check = json.loads(status.read_text().splitlines()[-1])
                self.assertTrue(check["partial_line"])
                self.assertEqual(check["offset_end"], len('first\n'))
                with source.open("a") as writer:
                    writer.write('ial\n')
                self.assertTrue(collect_access_once("first", input_file, output_file, status, audit=True))
                self.assertFalse(json.loads(status.read_text().splitlines()[-1])["partial_line"])
                (root / "replacement").write_text('replacement\n')
                (root / "replacement").replace(source)
                collect_access_once("first", input_file, output_file, status, audit=True)
                self.assertFalse(json.loads(status.read_text().splitlines()[-1])["identity_ok"])
            rows = [json.loads(line) for line in output.read_text().splitlines()]
            self.assertEqual([row["raw_line"] for row in rows], ["first", "partial"])
            self.assertEqual(rows[0]["offset_end"], rows[1]["offset_start"])


if __name__ == "__main__":
    unittest.main()
