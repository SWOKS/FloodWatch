from datetime import datetime, timedelta
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch

from floodwatch import live
from floodwatch.replay import DEFAULT_RUNS_DIR
from floodwatch.core.window_report import load_report_data
from floodwatch.core.timeline import RecentRecording


class LiveChecks(unittest.TestCase):
    def test_stream_and_archive_share_the_causal_slice(self):
        existing = DEFAULT_RUNS_DIR / "run-2026-11-21-coverage-001" / "lab-nginx-pilot"
        with TemporaryDirectory() as temporary, patch.object(live, "SOURCE", existing.name):
            journal = live.Journal(Path(temporary))
            observations = (existing / "access_observed.jsonl").read_text().splitlines(keepends=True)
            observed_at = datetime.fromisoformat(json.loads(observations[0])["observed_at"])
            first = observed_at + timedelta(seconds=2)
            second = first + timedelta(seconds=5)
            with journal:
                # The live reader sees records in two batches. The archive has both batches.
                path = journal.paths["access_lines"]
                path.write_text("".join(observations[:10]))
                issued = journal.snapshot(first)
                with path.open("a", encoding="utf-8") as output:
                    output.writelines(observations[10:])
                closed = journal.snapshot(second)

            recording = RecentRecording(load_report_data([(existing.name, journal.directory)], observed=True))
            self.assertEqual(issued, recording.at(first))
            self.assertEqual(closed, recording.at(second))
            self.assertTrue(issued["sources"][0]["access_lines"])
            self.assertGreater(len(closed["sources"][0]["access_lines"]), len(issued["sources"][0]["access_lines"]))

    def test_rotated_file_reports_a_read_failure_and_records_the_new_identity(self):
        with TemporaryDirectory() as temporary:
            directory = Path(temporary)
            path = directory / "access.jsonl"
            status = directory / "status.jsonl"
            path.write_text("previous request\n")
            with (directory / "observed.jsonl").open("a+", encoding="utf-8") as output:
                reader = live.LogReader(path, output, status)
                try:
                    reader.read()
                    with path.open("a", encoding="utf-8") as stream:
                        stream.write("new request\n")
                    reader.read()
                    path.rename(directory / "access.previous")
                    path.write_text("replacement log\n")
                    reader.read()
                    reader.read()
                finally:
                    reader.close()
                output.seek(0)
                rows = [json.loads(line) for line in output]
            self.assertEqual([row["raw_line"] for row in rows], ["new request", "replacement log"])
            self.assertNotEqual(rows[0]["file_id"], rows[1]["file_id"])
            self.assertEqual([json.loads(line)["ok"] for line in status.read_text().splitlines()],
                             [True, True, False, True])

    def test_busy_and_mismatched_stop_leave_the_running_session_alone(self):
        observation = live.LiveObservation(Path("."), 30, None)
        observation.session = Mock(run_id="owned-run")
        observation.session.thread.is_alive.return_value = True
        with self.assertRaisesRegex(live.NotReady, "уже запущено"):
            observation.start()
        with self.assertRaisesRegex(live.NotReady, "не соответствует"):
            observation.stop("another-run")
        observation.session.request_stop.assert_not_called()


if __name__ == "__main__":
    unittest.main()
