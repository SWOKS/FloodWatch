"""Write deterministic, offline HTTP event fixtures for the analytics pipeline."""

from collections import Counter
from contextlib import ExitStack
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
from random import Random

from .data import PARTITIONS, TARGET_SOURCE, write_json

from floodwatch.core.coverage import DECISION_DELAY_SECONDS, PROFILE, PROBE_PATH, config_digest, nginx_config
from floodwatch.core.timeline import LIVE_RECORDING_PROFILE


SOURCE = "synthetic-nginx"
FIXTURE_WINDOWS = 34
DEFAULT_SEED = 20261202
MANIFEST_VERSION = "offline_http_fixture_v1"


@dataclass(frozen=True)
class WindowSpec:
    kind: str
    requests: int
    episode: int | None = None
    ip_pool: int | None = None
    path_bias: float = 0.0
    latency: float = 1.0


def emit(stream, item):
    stream.write(json.dumps(item, separators=(",", ":"), ensure_ascii=False) + "\n")


def at(moment, offset=0):
    return (moment + timedelta(seconds=offset)).isoformat()


def fixture_window(random, slot, episode_span):
    """Return a scripted client class and a fixture request count for one window."""
    if episode_span is not None and episode_span[0] <= slot < episode_span[1]:
        return "attack", random.randint(14, 53)
    if slot in (6, 7, 9, 22, 23, 29):
        return "legitimate_surge", random.randint(18, 40)
    return "background", random.randint(0, 9)


def write_fixture(directory, run_id, start, random, episode_span=None, *,
                  scenario=None, family=None, label_gaps=(), reader_gaps=()):
    source_dir = directory / SOURCE
    source_dir.mkdir(parents=True)
    (source_dir / "nginx-main.conf").write_text(nginx_config(SOURCE), encoding="utf-8")
    schedule = scenario if scenario is not None else [
        WindowSpec(*fixture_window(random, slot, episode_span)) for slot in range(FIXTURE_WINDOWS)
    ]
    duration = len(schedule) * 5
    end_offset = duration + DECISION_DELAY_SECONDS
    write_json(directory / "run.json", {
        "run_id": run_id, "origin": "synthetic_test", "generator": MANIFEST_VERSION,
        "purpose": "Офлайн-синтетическая проверка аналитического контура",
        "started_at": at(start), "ended_at": at(start, end_offset), "state": "complete",
        "decision_delay_seconds": DECISION_DELAY_SECONDS,
        **({"scenario_family": family, "recording_profile": LIVE_RECORDING_PROFILE}
           if family is not None else {}),
        "sources": [{
            "server_id": SOURCE, "directory": SOURCE,
            "coverage_profile": {"name": PROFILE, "config_sha256": config_digest(SOURCE),
                                 "verified_at": at(start, -2)},
        }],
    })
    counts = Counter()
    offset = 0
    file_id, error_file_id = [1, 1], [1, 2]
    with ExitStack() as stack:
        def open_log(name):
            return stack.enter_context(name.open("w", encoding="utf-8"))

        access = open_log(source_dir / "access.jsonl")
        observed = open_log(source_dir / "access_observed.jsonl")
        probes = open_log(source_dir / "log_probes.jsonl")
        status = open_log(source_dir / "access_reader_status.jsonl")
        producer = open_log(source_dir / "producer_reader_status.jsonl")
        client = open_log(directory / "scenario_requests.jsonl")
        labels = open_log(directory / "scenario_labels.jsonl")

        def log_event(event_at, seen_at, **fields):
            nonlocal offset
            row = {
                "server_id": SOURCE, "event_at": event_at, "source_pid": "1",
                "source_generation": run_id, "method": "GET", **fields,
            }
            line = json.dumps(row, separators=(",", ":"))
            after = offset + len(line.encode("utf-8")) + 1
            access.write(line + "\n")
            emit(observed, {
                "server_id": SOURCE, "file_id": file_id, "observed_at": seen_at,
                "raw_line": line, "offset_start": offset, "offset_end": after,
            })
            offset = after

        for slot, window in enumerate(schedule):
            emit(labels, {
                "run_id": run_id, "server_id": SOURCE, "label_source": TARGET_SOURCE,
                "window_start": at(start, slot * 5), "window_end": at(start, (slot + 1) * 5),
                "attack": int(window.kind == "attack"), "label_complete": slot not in label_gaps,
            })
        for second in range(-1, end_offset):
            beginning_offset = offset
            requests = 0
            probe_id = f"{run_id}-probe-{second}"
            emit(probes, {
                "server_id": SOURCE, "probe_id": probe_id, "ok": True,
                "attempted_at": at(start, second), "observed_at": at(start, second + 0.01),
            })
            log_event(at(start, second), at(start, second + 0.03), event_kind="log_probe",
                      probe_id=probe_id, client_ip="192.0.2.1", path=PROBE_PATH,
                      status=204, body_bytes=0, request_time=0)

            if 0 <= second < duration:
                window = schedule[second // 5]
                kind = window.kind
                base, remainder = divmod(window.requests, 5)
                requests = base + (second % 5 < remainder)
                completed = []
                for index in range(requests):
                    requested = second + 0.1 + index * 0.025
                    request_id = f"{run_id}-request-{second}-{index}"
                    traffic_class = "attack" if kind == "attack" else "normal"
                    # The schedule is the ground truth. The server event carries
                    # aggregate behavior and a join ID, but never the client class.
                    emit(client, {
                        "kind": "request_started", "run_id": run_id, "server_id": SOURCE,
                        "request_id": request_id, "requested_at": at(start, requested),
                        "traffic_class": traffic_class,
                        **({"episode_id": (f"{run_id}-episode" if window.episode is None
                                           else f"{run_id}-episode-{window.episode}")}
                           if kind == "attack" else {"traffic_kind": kind}),
                    })
                    counts[traffic_class] += 1
                    path = random.choice(("/", "/news", "/search", "/favicon.ico"))
                    if window.ip_pool is None:
                        if kind == "attack" and random.random() < 0.7:
                            path = "/search"
                        ip_pool = 3 if kind == "attack" else 24
                    else:
                        if random.random() < window.path_bias:
                            path = "/search"
                        ip_pool = window.ip_pool
                    status_code = random.choices((200, 404, 503), (80, 14, 6))[0]
                    fields = {
                        "event_kind": "http_request", "client_request_id": request_id,
                        "client_ip": f"192.0.2.{random.randint(2, ip_pool + 1)}", "path": path,
                        "status": status_code, "body_bytes": random.randint(0, 1600),
                        "request_time": round(window.latency * random.uniform(0.002, 0.07), 3),
                    }
                    if scenario is None:
                        # Keep the older fixture's original second-resolution log format.
                        completion, receipt = second, second + 0.42 + index * 0.025
                    else:
                        completion = requested + fields["request_time"]
                        receipt = completion + 0.22
                    completed.append((completion, receipt, fields))
                for completion, receipt, fields in sorted(completed, key=lambda event: event[0]):
                    log_event(at(start, completion), at(start, receipt), **fields)

            emit(status, {
                "server_id": SOURCE, "file_id": file_id, "observed_at": at(start, second + 0.84),
                "ok": second // 5 not in reader_gaps, "identity_ok": True, "partial_line": False,
                "offset_start": beginning_offset, "offset_end": offset, "lines_read": 1 + requests,
            })
            emit(producer, {
                "server_id": SOURCE, "file_id": error_file_id, "observed_at": at(start, second + 0.89),
                "ok": True, "identity_ok": True, "partial_line": False,
                "offset_start": 0, "offset_end": 0, "lines_read": 0,
            })
    write_json(directory / "recording_validation.json", {
        "purpose": "Согласованность полей офлайн-генератора",
        "all_request_ids_matched": True, "observations_match_access_logs": True,
        "requests": sum(counts.values()), "source_request_counts": {SOURCE: sum(counts.values())},
        "traffic_class_counts": dict(counts),
    })


def simulate(output: Path, seed=DEFAULT_SEED):
    output.mkdir(parents=True, exist_ok=True)
    if any(output.iterdir()):
        raise ValueError(f"Файлы уже есть в {output}. Выбери новый каталог для синтетической проверки.")
    random = Random(seed)
    start = datetime(2025, 1, 1, tzinfo=timezone.utc)
    assignments = []
    for partition in PARTITIONS:
        for length in (10, 14):
            index = len(assignments)
            run_id = f"synthetic-{seed}-{index + 1:02d}"
            first = random.randint(10, 13)
            write_fixture(output / "runs" / run_id, run_id, start + timedelta(days=index),
                          Random(random.randrange(2**32)), (first, first + length))
            assignments.append({"run_id": run_id, "group": run_id, "split": partition})
    run_id = f"synthetic-{seed}-benign"
    write_fixture(output / "runs" / run_id, run_id, start + timedelta(days=len(assignments)),
                  Random(random.randrange(2**32)), None)
    assignments.append({"run_id": run_id, "group": run_id, "split": "test"})
    write_json(output / "split.json", {"runs": assignments})
    return {
        "status": "generated", "provenance": "synthetic_test", "generator": MANIFEST_VERSION,
        "seed": seed, "runs_dir": str(output / "runs"), "split": str(output / "split.json"),
        "run_count": len(assignments),
    }
