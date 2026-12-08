"""Adapt the existing replay and feature export to the v0 HTTP contract."""

from dataclasses import dataclass
from datetime import datetime
from itertools import groupby
from pathlib import Path
import re
import sys


PROJECT_DIR = Path(__file__).resolve().parents[1]
DEFAULT_RUNS_DIR = PROJECT_DIR / "data" / "lab"
# The existing scripts also run directly, with flat sibling imports.
sys.path.insert(0, str(PROJECT_DIR / "exercises"))

from compare_pilot_windows import parse_report_time
from export_features import feature_rows
from prepare_run import load_run


RULE_VERSION = "request_count_threshold_v1"
DEFAULT_THRESHOLD = 30
MAX_THRESHOLD = 2**53 - 1  # Largest integer the browser can represent exactly.


@dataclass(frozen=True)
class RecordedRun:
    path: Path
    run_id: str
    origin: str
    started_at: datetime
    ended_at: datetime
    source_ids: tuple[str, ...]

    def summary(self):
        return {
            "run_id": self.run_id,
            "origin": self.origin,
            "started_at": self.started_at,
            "ended_at": self.ended_at,
            "source_ids": self.source_ids,
        }


def run_catalog(root: Path) -> dict[str, RecordedRun]:
    runs = {}
    root = root.resolve()
    if not root.is_dir():
        return runs

    for candidate in sorted(root.iterdir()):
        if candidate.is_symlink() or not (candidate / "run.json").is_file():
            continue
        try:
            path, manifest = load_run(candidate)
            run_id = manifest["run_id"]
            if (
                manifest.get("state") != "complete"
                or candidate.name != run_id
                or re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]*", run_id) is None
            ):
                continue
            started = parse_report_time(manifest["started_at"], "started_at")
            ended = parse_report_time(manifest["ended_at"], "ended_at")
            sources = manifest["sources"]
            source_ids = tuple(source["server_id"] for source in sources)
            origin = manifest.get("origin", "recorded_run")
            delay = manifest.get("decision_delay_seconds", 0)
            if (
                ended <= started
                or any(not isinstance(source_id, str) or not source_id.strip() for source_id in source_ids)
                or not isinstance(origin, str)
                or type(delay) not in (int, float)
                or not 0 <= delay < 5
                or not any((path / source["directory"] / "access_observed.jsonl").is_file() for source in sources)
            ):
                continue
        except (OSError, ValueError, TypeError, KeyError, AttributeError, RuntimeError):
            continue
        runs[run_id] = RecordedRun(path, run_id, origin, started, ended, source_ids)
    return runs


def positive_threshold(value: str | int) -> int:
    if type(value) is int:
        threshold = value
    elif isinstance(value, str) and re.fullmatch(r"[0-9]+", value):
        threshold = int(value)
    else:
        raise ValueError("FLOODWATCH_THRESHOLD должен быть целым положительным числом")
    if not 0 < threshold <= MAX_THRESHOLD:
        raise ValueError(f"FLOODWATCH_THRESHOLD должен быть от 1 до {MAX_THRESHOLD}")
    return threshold


def baseline_decision(request_count: int | None, coverage: str, threshold: int) -> str:
    if coverage != "complete" or request_count is None:
        return "unavailable"
    return "alert" if request_count >= threshold else "normal"


def replay_steps(run_dir: Path, threshold: int, assess=None) -> tuple[dict, ...]:
    steps = []
    for index, (_, group) in enumerate(
        groupby(feature_rows(run_dir), key=lambda row: row["decision_at"])
    ):
        steps.append(window_step(group, index, threshold, assess))
    return tuple(steps)


def window_step(rows, index, threshold, assess=None):
    rows = list(rows)
    first = rows[0]
    sources = []
    for row in rows:
        quality = row["data_quality"]
        count = row["features"]["request_count"]
        coverage = quality["log_coverage"]
        source = {
            "server_id": row["server_id"],
            "request_count": count,
            "coverage": coverage,
            "decision": baseline_decision(count, coverage, threshold),
            "issues": list(dict.fromkeys(quality["issues"])),
            "late_lines_received": quality["late_lines_received"],
        }
        if assess is not None:
            source["analytics"] = assess(row)
        sources.append(source)
    return {
        "step": index,
        "window_start": first["window_start"],
        "window_end": first["window_end"],
        "decision_at": first["decision_at"],
        "decision_delay_seconds": first["decision_delay_seconds"],
        "sources": sources,
    }
