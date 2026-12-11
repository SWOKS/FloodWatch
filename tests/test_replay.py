import io
import json
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from datetime import datetime
from pathlib import Path
from unittest.mock import patch

from floodwatch.core import window_report as report
from floodwatch.core import timeline as replay


class ReplayChecks(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory(prefix="floodwatch-replay-")
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.manifest = {
            "run_id": "synthetic-replay-check",
            "state": "complete",
            "started_at": "2026-11-21T10:00:00.200000+00:00",
            "ended_at": "2026-11-21T10:00:15.200000+00:00",
            "sources": [{"server_id": name, "directory": name} for name in ("first", "second")],
        }
        self.write_manifest()
        self.sources = []
        for name in ("first", "second"):
            directory = self.root / name
            directory.mkdir()
            self.sources.append((name, directory))
            for filename in ("access_observed.jsonl", "status.jsonl", "access_reader_status.jsonl"):
                self.write(name, filename, [])
        self.write("first", "access_observed.jsonl", [
            self.observation("first", 1, 2),
            self.observation("first", 6, 12),
            self.observation("first", 11, 15),
        ])
        self.write("second", "access_observed.jsonl", [self.observation("second", 6, 8)])
        self.write("first", "access_reader_status.jsonl", [
            self.reader_check(2),
            self.reader_check(7, ok=False),
            self.reader_check(12),
            self.reader_check(16, ok=False),
        ])
        self.write("first", "status.jsonl", [
            self.snapshot(1, 1), self.snapshot(4, 2),
            self.snapshot(7, None), self.snapshot(12, 1),
        ])

    def time(self, second):
        return f"2026-11-21T10:00:{second:02d}+00:00"

    def write_manifest(self):
        (self.root / "run.json").write_text(json.dumps(self.manifest), encoding="utf-8")

    def write(self, name, filename, records):
        (self.root / name / filename).write_text(
            "".join(json.dumps(record) + "\n" for record in records), encoding="utf-8",
        )

    def observation(self, name, event_second, observed_second):
        event = {
            "server_id": name, "event_at": self.time(event_second),
            "client_ip": "127.0.0.1", "method": "GET", "path": "/synthetic-test",
            "status": 200, "body_bytes": 1, "request_time": 0.1,
        }
        return {
            "server_id": name, "observed_at": self.time(observed_second),
            "raw_line": json.dumps(event), "origin": "synthetic_functional_test",
        }

    def reader_check(self, second, ok=True):
        return {
            "server_id": "first", "observed_at": self.time(second), "ok": ok,
            "lines_read": 1 if ok else 0, "error": None if ok else "учебный сбой чтения",
        }

    def snapshot(self, second, active):
        raw = None
        if active is not None:
            raw = f"Active connections: {active}\nserver accepts handled requests\n 1 1 1\nReading: 0 Writing: {active} Waiting: 0\n"
        return {
            "server_id": "first", "observed_at": self.time(second),
            "ok": active is not None, "raw_status": raw,
            "error": "учебный сбой HTTP" if active is None else None,
        }

    def count(self, frame, name):
        stats = frame["report"]["window_stats"].get((name, frame["window_start"]))
        return stats["request_count"] if stats else 0

    def test_aligned_steps_and_partial_recording(self):
        frames = list(replay.replay_frames(self.root))
        self.assertEqual([frame["decision_at"].second for frame in frames], [5, 10, 15])
        self.assertEqual([frame["window_start"].second for frame in frames], [0, 5, 10])
        self.assertEqual([frame["partial_start"] for frame in frames], [True, False, False])
        self.assertEqual([self.count(frame, "first") for frame in frames], [1, 0, 1])
        self.assertEqual([self.count(frame, "second") for frame in frames], [0, 1, 0])

    def test_exact_cutoff_and_late_arrival(self):
        frames = list(replay.replay_frames(self.root))
        self.assertEqual(self.count(frames[1], "first"), 0)
        self.assertEqual(self.count(frames[2], "first"), 1)
        old_key = ("first", datetime.fromisoformat(self.time(5)))
        self.assertNotIn(old_key, frames[1]["report"]["window_stats"])
        self.assertEqual(frames[2]["report"]["window_stats"][old_key]["request_count"], 1)
        self.assertEqual([frame["late_received"]["first"] for frame in frames], [0, 0, 1])

    def test_errors_and_recovery_are_visible_at_their_own_time(self):
        frames = list(replay.replay_frames(self.root))
        messages = [report.reader_state_at(frame["report"]["readers"]["first"], frame["decision_at"], 5)[0] for frame in frames]
        self.assertEqual(messages, ["последнее чтение успешно", "ошибка чтения", "последнее чтение успешно"])
        for frame, expected in zip(frames, ([1, 2], [None], [1])):
            key = ("first", frame["window_start"])
            self.assertEqual(frame["report"]["snapshots_by_window"][key], expected)

    def test_recording_files_are_loaded_once(self):
        frames = replay.replay_frames(self.root)
        next(frames)
        for path in self.root.glob("*/*.jsonl"):
            path.unlink()
        remaining = list(frames)
        self.assertEqual([self.count(frame, "first") for frame in remaining], [0, 1])

    def test_replay_matches_individual_reports(self):
        for frame in replay.replay_frames(self.root):
            output = io.StringIO()
            with redirect_stdout(output):
                report.print_report(self.sources, frame["decision_at"])
            key = ("first", frame["window_start"])
            prefix = f"first | {frame['window_start']} | "
            row, = (line for line in output.getvalue().splitlines() if line.startswith(prefix))
            columns = row.split(" | ")
            self.assertEqual(int(columns[3]), self.count(frame, "first"))
            self.assertEqual(columns[2], str(frame["report"]["snapshots_by_window"][key]))
            self.assertEqual(tuple(map(int, columns[4:6])), report.reader_check_counts(frame["report"], key))

    def test_missing_files_are_unknown_instead_of_zero(self):
        (self.root / "first" / "access_observed.jsonl").unlink()
        (self.root / "first" / "access_reader_status.jsonl").unlink()
        first = next(replay.replay_frames(self.root))
        output = io.StringIO()
        with redirect_stdout(output):
            replay.print_replay_frame(first)
        self.assertIn("first | нет данных о получении", output.getvalue())
        self.assertIn("first | нет файла проверок", output.getvalue())

    def test_speed_controls_waiting_without_changing_results(self):
        fast = io.StringIO()
        with redirect_stdout(fast), patch.object(replay, "sleep") as pause:
            count = replay.replay_run(self.root, speed=0)
        self.assertEqual(count, 3)
        pause.assert_not_called()
        clock = [100.0]
        waits = []
        def sleep(seconds):
            waits.append(seconds)
            clock[0] += seconds
        paced = io.StringIO()
        with redirect_stdout(paced), patch.object(replay, "monotonic", side_effect=lambda: clock[0]), patch.object(replay, "sleep", side_effect=sleep):
            replay.replay_run(self.root, speed=2)
        self.assertEqual(waits, [2.5, 2.5])
        self.assertEqual(fast.getvalue(), paced.getvalue())

    def test_cli_output_has_explicit_intervals_and_separate_counts(self):
        output = io.StringIO()
        with patch("sys.argv", ["timeline.py", str(self.root)]), redirect_stdout(output):
            replay.main()
        text = output.getvalue()
        self.assertIn(f"Окно запросов [{self.time(5)}, {self.time(10)})", text)
        self.assertIn("успешных проверок чтения | ошибок чтения", text)
        self.assertIn("поздние строки для более ранних окон", text)
        self.assertIn("показано шагов 3", text)

    def test_short_recording_and_invalid_parameters(self):
        self.manifest["ended_at"] = "2026-11-21T10:00:01+00:00"
        self.write_manifest()
        output = io.StringIO()
        with redirect_stdout(output):
            self.assertEqual(replay.replay_run(self.root), 0)
        self.assertIn("ещё нет завершившихся", output.getvalue())
        for options in ({"speed": -1}, {"speed": float("nan")}, {"reader_max_age": 0}):
            with self.subTest(options=options), redirect_stdout(io.StringIO()):
                with self.assertRaises(ValueError):
                    replay.replay_run(self.root, **options)
        with patch("sys.argv", ["timeline.py", str(self.root), "--speed", "-1"]), redirect_stderr(io.StringIO()), redirect_stdout(io.StringIO()):
            with self.assertRaises(SystemExit) as error:
                replay.main()
        self.assertEqual(error.exception.code, 1)


if __name__ == "__main__":
    unittest.main()
