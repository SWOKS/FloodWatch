import io
import json
import tempfile
import unittest
from contextlib import redirect_stdout
from datetime import datetime, timedelta
from pathlib import Path
from unittest.mock import patch

from floodwatch.core import feature_export as exporter
from floodwatch.core.features import FEATURE_NAMES, FEATURE_SCHEMA, build_window_features


class FeatureCalculationChecks(unittest.TestCase):
    def setUp(self):
        self.start = datetime.fromisoformat("2026-11-21T10:00:00+00:00")
        self.decision = self.start + timedelta(seconds=5)

    def event(self, second=1, observed=2, server="first", ip="127.0.0.1", path="/a", status=200, size=10, duration=0.1):
        return {
            "server_id": server,
            "event_at": self.start + timedelta(seconds=second),
            "observed_at": self.start + timedelta(seconds=observed),
            "client_ip": ip, "path": path, "status": status,
            "body_bytes": size, "request_time": duration,
        }

    def test_nine_features_have_known_values_and_fixed_order(self):
        events = [
            self.event(size=10, duration=0.1),
            self.event(second=2, observed=3, status=404, size=20, duration=0.2),
            self.event(second=3, observed=4, path="/b", status=503, size=30, duration=0.3),
            self.event(second=4, observed=5, ip="127.0.0.2", path="/c", size=40, duration=0.4),
        ]
        actual = build_window_features(events, "first", self.start, self.decision, "complete")
        self.assertEqual(tuple(actual), FEATURE_NAMES)
        self.assertEqual(actual, {
            "request_count": 4, "body_bytes_sum": 100,
            "unique_ips": 2, "top_ip_share": 0.75,
            "unique_paths": 3, "top_path_share": 0.5,
            "share_4xx": 0.25, "share_5xx": 0.25,
            "mean_request_time": 0.25,
        })

    def test_window_source_and_availability_are_filtered(self):
        events = [
            self.event(second=0, observed=1),
            self.event(second=4, observed=5),
            self.event(second=4, observed=6),
            self.event(second=5, observed=5),
            self.event(server="second"),
        ]
        current = build_window_features(events, "first", self.start, self.decision)
        self.assertEqual(current["request_count"], 2)
        later = build_window_features(events, "first", self.start, self.decision + timedelta(seconds=1))
        self.assertEqual(later["request_count"], 3)

    def test_confirmed_empty_and_unknown_are_different(self):
        for coverage in ("unknown", "partial"):
            with self.subTest(coverage=coverage):
                features = build_window_features([], "first", self.start, self.decision, coverage)
                self.assertTrue(all(value is None for value in features.values()))
        complete = build_window_features([], "first", self.start, self.decision, "complete")
        self.assertTrue(all(value == 0 for value in complete.values()))

    def test_bad_duration_and_size_are_rejected_when_available(self):
        for event in (self.event(duration=float("nan")), self.event(duration=-1), self.event(size=-1)):
            with self.subTest(event=event):
                with self.assertRaises(ValueError):
                    build_window_features([event], "first", self.start, self.decision)
        future = self.event(observed=6, duration=float("nan"))
        features = build_window_features([future], "first", self.start, self.decision)
        self.assertTrue(all(value is None for value in features.values()))

    def test_feature_window_contract(self):
        for start, decision, coverage in [
            (self.start, self.start + timedelta(seconds=4), "unknown"),
            (self.start + timedelta(seconds=1), self.decision + timedelta(seconds=1), "unknown"),
            (self.start.replace(tzinfo=None), self.decision, "unknown"),
            (self.start, self.decision, "bad"),
        ]:
            with self.subTest(start=start, decision=decision, coverage=coverage):
                with self.assertRaises(ValueError):
                    build_window_features([], "first", start, decision, coverage)


class FeatureExportChecks(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory(prefix="floodwatch-feature-export-")
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.run = self.root / "run"
        self.run.mkdir()
        self.manifest = {
            "run_id": "synthetic-feature-check", "origin": "synthetic_functional_test",
            "state": "complete", "started_at": "2026-11-21T10:00:00.200000+00:00",
            "ended_at": "2026-11-21T10:00:10.200000+00:00",
            "sources": [{"server_id": name, "directory": name} for name in ("first", "second")],
        }
        (self.run / "run.json").write_text(json.dumps(self.manifest))
        for name in ("first", "second"):
            (self.run / name).mkdir()
            self.write(name, "access_observed.jsonl", [])
            self.write(name, "status.jsonl", [])
            self.write(name, "access_reader_status.jsonl", [{
                "server_id": name, "observed_at": f"2026-11-21T10:00:{second:02d}+00:00",
                "ok": True, "lines_read": 0, "error": None,
            } for second in (2, 4, 6, 9)])
        self.write("first", "access_observed.jsonl", [self.observation("first", 1, 2, 1.5)])
        self.output = self.root / "processed" / "features.jsonl"

    def write(self, name, filename, records):
        (self.run / name / filename).write_text(
            "".join(json.dumps(record) + "\n" for record in records), encoding="utf-8",
        )

    def observation(self, name, event_second, observed_second, duration):
        raw = {
            "server_id": name, "event_at": f"2026-11-21T10:00:{event_second:02d}+00:00",
            "client_ip": "127.0.0.1", "method": "GET", "path": "/sample?query=1",
            "status": 200, "body_bytes": 30, "request_time": duration,
        }
        return {
            "server_id": name, "observed_at": f"2026-11-21T10:00:{observed_second:02d}+00:00",
            "raw_line": json.dumps(raw),
        }

    def test_export_has_all_slots_and_source_provenance(self):
        self.assertEqual(exporter.export_features(self.run, self.output), 4)
        rows = [json.loads(line) for line in self.output.read_text().splitlines()]
        self.assertEqual([row["server_id"] for row in rows], ["first", "second", "first", "second"])
        self.assertTrue(all(row["feature_schema"] == FEATURE_SCHEMA for row in rows))
        self.assertTrue(all(row["run_id"] == self.manifest["run_id"] for row in rows))
        self.assertTrue(all(row["origin"] == "synthetic_functional_test" for row in rows))
        self.assertTrue(all(row["source_run"] == str(self.run) for row in rows))
        self.assertEqual(rows[0]["features"]["request_count"], 1)
        self.assertEqual(rows[0]["features"]["mean_request_time"], 1.5)
        self.assertEqual(rows[0]["data_quality"]["log_coverage"], "partial")
        self.assertEqual(rows[1]["observed_request_count"], 0)
        self.assertTrue(all(value is None for value in rows[1]["features"].values()))
        self.assertEqual(rows[2]["data_quality"]["log_coverage"], "unknown")

    def test_late_line_is_not_moved_into_the_next_feature_window(self):
        self.write("first", "access_observed.jsonl", [self.observation("first", 1, 6, 1.5)])
        rows = list(exporter.feature_rows(self.run))
        self.assertEqual(rows[0]["observed_request_count"], 0)
        self.assertEqual(rows[2]["observed_request_count"], 0)
        self.assertEqual(rows[2]["data_quality"]["late_lines_received"], 1)
        self.assertTrue(all(value is None for value in rows[0]["features"].values()))

    def test_missing_input_and_failed_read_do_not_erase_known_rows(self):
        (self.run / "second" / "access_observed.jsonl").unlink()
        self.write("first", "access_reader_status.jsonl", [{
            "server_id": "first", "observed_at": "2026-11-21T10:00:04+00:00",
            "ok": False, "lines_read": 1, "error": "synthetic read error",
        }])
        rows = list(exporter.feature_rows(self.run))
        self.assertEqual(rows[0]["features"]["request_count"], 1)
        self.assertIn("read_errors_in_window", rows[0]["data_quality"]["issues"])
        self.assertIsNone(rows[1]["observed_request_count"])
        self.assertTrue(all(value is None for value in rows[1]["features"].values()))

    def test_unparsed_lines_are_visible_in_quality(self):
        self.write("first", "access_observed.jsonl", [{
            "server_id": "first", "observed_at": "2026-11-21T10:00:02+00:00",
            "raw_line": "{broken json}",
        }])
        rows = list(exporter.feature_rows(self.run))
        self.assertEqual(rows[0]["data_quality"]["unparsed_lines_seen"], 1)
        self.assertIn("unparsed_log_lines_seen", rows[0]["data_quality"]["issues"])

    def test_existing_output_is_preserved(self):
        exporter.export_features(self.run, self.output)
        original = self.output.read_bytes()
        with self.assertRaises(FileExistsError):
            exporter.export_features(self.run, self.output)
        self.assertEqual(self.output.read_bytes(), original)

    def test_failed_export_does_not_publish_partial_file(self):
        self.write("first", "access_observed.jsonl", [
            self.observation("first", 1, 2, 1.5),
            self.observation("first", 6, 8, float("nan")),
        ])
        with self.assertRaises(ValueError):
            exporter.export_features(self.run, self.output)
        self.assertFalse(self.output.exists())
        self.assertEqual(list(self.output.parent.iterdir()), [])

    def test_cli_creates_jsonl(self):
        output = io.StringIO()
        with patch("sys.argv", ["feature_export.py", str(self.run), "--output", str(self.output)]), redirect_stdout(output):
            exporter.main()
        self.assertIn("Экспортировано строк 4", output.getvalue())
        self.assertEqual(len(self.output.read_text().splitlines()), 4)


if __name__ == "__main__":
    unittest.main()
