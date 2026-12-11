import io
import json
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from datetime import datetime
from pathlib import Path
from unittest.mock import patch

from floodwatch.core import window_report as report


class ReaderReportChecks(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory(prefix="floodwatch-report-reading-")
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.sources = []
        for name in ("first", "second"):
            directory = self.root / name
            directory.mkdir()
            (directory / "access.jsonl").touch()
            (directory / "access_observed.jsonl").touch()
            self.sources.append((name, directory))

    def write(self, name, filename, records):
        path = self.root / name / filename
        path.write_text(
            "".join(json.dumps(record) + "\n" for record in records),
            encoding="utf-8",
        )

    def check(self, name, at, ok=True, lines=0, error=None):
        return {
            "server_id": name,
            "observed_at": at,
            "ok": ok,
            "lines_read": lines,
            "error": error,
            "origin": "synthetic_functional_test",
        }

    def capture(self, at="2026-11-21T10:00:04+00:00", max_age=5):
        output = io.StringIO()
        decision_at = datetime.fromisoformat(at)
        with redirect_stdout(output):
            report.print_report(self.sources, decision_at, max_age)
        return output.getvalue()

    def window_row(self, output, name, at="2026-11-21 10:00:00+00:00"):
        prefix = f"{name} | {at} | "
        rows = [line for line in output.splitlines() if line.startswith(prefix)]
        self.assertEqual(len(rows), 1)
        return rows[0]

    def test_successful_checks_with_no_requests(self):
        checks = [
            self.check("first", "2026-11-21T10:00:01+00:00"),
            self.check("first", "2026-11-21T10:00:03+00:00"),
        ]
        self.write("first", "access_reader_status.jsonl", checks)
        output = self.capture()
        self.assertIn("first | последнее чтение успешно", output)
        self.assertIn("| 1.000 | 0 | —", output)
        self.assertTrue(self.window_row(output, "first").endswith("| 0 | 2 | 0"))

    def test_error_keeps_already_received_request(self):
        self.write("first", "access_reader_status.jsonl", [
            self.check("first", "2026-11-21T10:00:03+00:00", False, 1, "ошибка чтения файла"),
        ])
        event = {
            "server_id": "first", "event_at": "2026-11-21T10:00:01+00:00",
            "client_ip": "127.0.0.1", "method": "GET", "path": "/test",
            "status": 200, "body_bytes": 1, "request_time": 0.1,
        }
        self.write("first", "access_observed.jsonl", [{
            "server_id": "first", "observed_at": "2026-11-21T10:00:02+00:00",
            "raw_line": json.dumps(event),
        }])
        output = self.capture()
        self.assertIn("first | ошибка чтения", output)
        self.assertIn("ошибка чтения файла", output)
        self.assertTrue(self.window_row(output, "first").endswith("| 1 | 0 | 1"))

    def test_missing_and_empty_check_files_are_explicit(self):
        self.write("second", "access_reader_status.jsonl", [])
        output = self.capture()
        self.assertIn("first | нет файла проверок", output)
        self.assertIn("second | нет проверок к этому времени", output)

    def test_future_error_and_recovery_do_not_change_past(self):
        checks = [
            self.check("first", "2026-11-21T10:00:01+00:00"),
            self.check("first", "2026-11-21T10:00:03+00:00", False, 0, "сбой чтения"),
        ]
        self.write("first", "access_reader_status.jsonl", checks)
        before = self.capture()
        checks.extend([
            self.check("first", "2026-11-21T10:00:07+00:00", False, 0, "будущая ошибка"),
            self.check("first", "2026-11-21T10:00:08+00:00"),
        ])
        self.write("first", "access_reader_status.jsonl", checks)
        self.assertEqual(self.capture(), before)
        recovered = self.capture("2026-11-21T10:00:09+00:00")
        self.assertIn("first | последнее чтение успешно", recovered)
        self.assertTrue(self.window_row(recovered, "first").endswith("| 0 | 1 | 1"))
        self.assertTrue(self.window_row(recovered, "first", "2026-11-21 10:00:05+00:00").endswith("| 0 | 1 | 1"))

    def test_status_from_future_is_not_reported_as_current(self):
        self.write("first", "access_reader_status.jsonl", [
            self.check("first", "2026-11-21T10:00:08+00:00", False, 0, "будущая ошибка"),
        ])
        output = self.capture()
        self.assertIn("first | нет проверок к этому времени", output)
        self.assertNotIn("будущая ошибка", output)
        self.assertNotIn("2026-11-21 10:00:05+00:00", output)

    def test_freshness_boundary_and_custom_limit(self):
        self.write("first", "access_reader_status.jsonl", [
            self.check("first", "2026-11-21T10:00:00+00:00"),
        ])
        self.assertNotIn("проверка устарела", self.capture("2026-11-21T10:00:05+00:00"))
        self.assertIn("проверка устарела", self.capture("2026-11-21T10:00:05.000001+00:00"))
        self.assertNotIn("проверка устарела", self.capture("2026-11-21T10:00:07+00:00", max_age=10))

    def test_sources_and_channels_are_independent(self):
        self.write("first", "access_reader_status.jsonl", [
            self.check("first", "2026-11-21T10:00:03+00:00"),
        ])
        self.write("first", "status.jsonl", [{
            "server_id": "first", "observed_at": "2026-11-21T10:00:03+00:00",
            "ok": False, "raw_status": None, "error": "HTTP недоступен",
        }])
        self.write("second", "access_reader_status.jsonl", [
            self.check("second", "2026-11-21T10:00:03+00:00", False, 0, "журнал недоступен"),
        ])
        output = self.capture()
        self.assertIn("first | последнее чтение успешно", output)
        self.assertIn("second | ошибка чтения", output)
        self.assertTrue(self.window_row(output, "first").endswith("| [None] | 0 | 1 | 0"))
        self.assertTrue(self.window_row(output, "second").endswith("| нет снимков | 0 | 0 | 1"))

    def test_successful_reader_does_not_replace_missing_observations(self):
        (self.root / "first" / "access_observed.jsonl").unlink()
        self.write("first", "access_reader_status.jsonl", [
            self.check("first", "2026-11-21T10:00:03+00:00", lines=1),
        ])
        output = self.capture()
        self.assertIn("first | последнее чтение успешно", output)
        self.assertTrue(self.window_row(output, "first").endswith("| нет данных о получении | 1 | 0"))

    def test_last_check_is_selected_by_time(self):
        self.write("first", "access_reader_status.jsonl", [
            self.check("first", "2026-11-21T10:00:03+00:00", False, 0, "поздний сбой"),
            self.check("first", "2026-11-21T10:00:01+00:00"),
        ])
        self.assertIn("first | ошибка чтения", self.capture())

    def test_cli_uses_cutoff_and_age_limit(self):
        manifest = {"state": "complete", "sources": [
            {"server_id": name, "directory": name} for name, _ in self.sources
        ]}
        (self.root / "run.json").write_text(json.dumps(manifest), encoding="utf-8")
        self.write("first", "access_reader_status.jsonl", [
            self.check("first", "2026-11-21T10:00:00+00:00"),
        ])
        arguments = ["window_report.py", str(self.root), "--at", "2026-11-21T13:00:07+03:00"]
        output = io.StringIO()
        with patch("sys.argv", arguments + ["--reader-max-age", "10"]), redirect_stdout(output):
            report.main()
        self.assertIn("2026-11-21T10:00:07+00:00", output.getvalue())
        self.assertNotIn("проверка устарела", output.getvalue())
        with patch("sys.argv", arguments + ["--reader-max-age", "-1"]), redirect_stderr(io.StringIO()):
            with self.assertRaises(SystemExit) as error:
                report.main()
        self.assertEqual(error.exception.code, 1)

    def test_reader_check_requires_timezone_and_expected_source(self):
        for change in ({"observed_at": "2026-11-21T10:00:03"}, {"server_id": "wrong"}, {"ok": "false"}):
            with self.subTest(change=change):
                check = self.check("first", "2026-11-21T10:00:03+00:00")
                check.update(change)
                self.write("first", "access_reader_status.jsonl", [check])
                with self.assertRaises(ValueError):
                    self.capture()


if __name__ == "__main__":
    unittest.main()
