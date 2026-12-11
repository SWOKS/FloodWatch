import argparse
from bisect import bisect_left, bisect_right
import json
from operator import itemgetter
from datetime import timedelta
from pathlib import Path
from time import monotonic, sleep

from floodwatch.core.window_report import (
    build_report,
    load_report_data,
    parse_report_time,
    print_reader_states,
    reader_check_counts,
    reader_state_at,
)
from floodwatch.core.recordings import load_run
from floodwatch.core.windows import WINDOW_SIZE, window_start
from floodwatch.core.coverage import coverage_at, valid_profile


def window_quality(frame, server_id, reader_max_age):
    data = frame["report"]
    key = (server_id, frame["window_start"])
    stats = data["window_stats"].get(key)
    observed_count = stats["request_count"] if stats else 0
    successes, errors = reader_check_counts(data, key)
    state, latest, age = reader_state_at(
        data["readers"][server_id], frame["decision_at"], reader_max_age,
    )
    unparsed_count = sum(
        event["server_id"] == server_id and event["observed_at"] >= frame["window_start"]
        for event in data["unparsed_events"]
    )
    issues = []
    if frame["partial_start"]:
        issues.append("recording_started_inside_window")
    if server_id in data["missing_logs"]:
        observed_count = None
        issues.append("missing_observations")
    if successes is None:
        issues.append("no_reader_checks_in_window")
    if errors:
        issues.append("read_errors_in_window")
    if latest is None:
        issues.append("no_reader_status")
    else:
        if not latest["ok"]:
            issues.append("last_read_failed")
        if age > reader_max_age:
            issues.append("last_read_stale")
    if unparsed_count:
        issues.append("unparsed_log_lines_seen")

    coverage, coverage_issues, evidence = frame["coverage"][server_id]
    if issues:
        coverage = "partial" if frame["partial_start"] or errors or unparsed_count else "unknown"
    issues.extend(coverage_issues)
    return observed_count, {
        "log_coverage": coverage,
        "issues": issues,
        "reader_state": state,
        "reader_checked_at": latest["observed_at"].isoformat() if latest else None,
        "reader_age_seconds": age,
        "successful_read_checks": successes,
        "failed_read_checks": errors,
        "unparsed_lines_seen": unparsed_count,
        "late_lines_received": frame["late_received"][server_id],
        "coverage_evidence": evidence,
        "control_requests_in_window": sum(
            event["server_id"] == server_id
            and frame["window_start"] <= event["event_at"] < frame["window_end"]
            for event in data["control_events"]
        ),
    }


def replay_frames(run_dir, reader_max_age=5):
    if not 0 < reader_max_age < float("inf"):
        raise ValueError("reader_max_age должен быть конечным числом > 0")
    run_dir, manifest = load_run(run_dir)
    started_at = parse_report_time(manifest["started_at"], "started_at")
    ended_at = parse_report_time(manifest["ended_at"], "ended_at")
    if ended_at < started_at:
        raise ValueError("ended_at должен быть не раньше started_at")
    sources = [
        (source["server_id"], run_dir / source["directory"])
        for source in manifest["sources"]
    ]
    recording = load_report_data(sources, observed=True)
    delay_seconds = manifest.get("decision_delay_seconds", 0)
    if not isinstance(delay_seconds, (int, float)) or not 0 <= delay_seconds < 5:
        raise ValueError("decision_delay_seconds должен быть >= 0 и < 5")
    delay = timedelta(seconds=delay_seconds)
    profiles = {source["server_id"]: valid_profile(source, run_dir / source["directory"]) for source in manifest["sources"]}
    recent = RecentRecording(recording) if manifest.get("recording_profile") == LIVE_RECORDING_PROFILE else None
    decision_at = window_start(started_at) + WINDOW_SIZE + delay
    while decision_at <= ended_at:
        current_recording = recent.at(decision_at) if recent else recording
        yield decision_frame(
            current_recording, profiles, started_at, ended_at, decision_at, delay_seconds, reader_max_age,
        )
        decision_at += WINDOW_SIZE


# New live archives keep an explicit evidence horizon. Existing profiles keep their original semantics.
LIVE_RECORDING_PROFILE = "rolling_live_v1"
LIVE_EVIDENCE_AGE = timedelta(seconds=20)
JOURNAL_FIELDS = (
    "access_lines", "snapshot_lines", "reader_lines", "probe_lines", "producer_status_lines",
)


class RecentRecording:
    """Index received records once, then take a bounded, causally filtered snapshot."""

    def __init__(self, recording):
        self.sources = [
            (source, {name: self._indexed(source[name]) for name in JOURNAL_FIELDS})
            for source in recording["sources"]
        ]

    @staticmethod
    def _indexed(lines):
        if lines is None:
            return None
        return sorted(
            ((parse_report_time(json.loads(line)["observed_at"], "observed_at"), line) for line in lines),
            key=itemgetter(0),
        )

    def at(self, decision_at):
        def span(pairs):
            if pairs is None:
                return None
            first = bisect_left(pairs, decision_at - LIVE_EVIDENCE_AGE, key=itemgetter(0))
            last = bisect_right(pairs, decision_at, key=itemgetter(0))
            return [line for _, line in pairs[first:last]]

        return {"observed": True, "sources": [
            {**source, **{name: span(pairs) for name, pairs in journals.items()}}
            for source, journals in self.sources
        ]}


def decision_frame(recording, profiles, started_at, ended_at, decision_at, delay_seconds, reader_max_age=5):
    interval_end = decision_at - timedelta(seconds=delay_seconds)
    interval_start = interval_end - WINDOW_SIZE
    data = build_report(recording, decision_at, reader_max_age)
    late_received = {source["server_id"]: 0 for source in recording["sources"]}
    for event in data["events"]:
        if decision_at - WINDOW_SIZE < event["observed_at"] <= decision_at and event["event_at"] < interval_start:
            late_received[event["server_id"]] += 1
    coverage = {
        source["server_id"]: coverage_at(
            source, profiles[source["server_id"]], interval_start, interval_end, decision_at,
        ) for source in recording["sources"]
    }
    frame = {
        "decision_at": decision_at,
        "window_start": interval_start,
        "window_end": interval_end,
        "decision_delay_seconds": delay_seconds,
        "coverage": coverage,
        "recording_started_at": started_at,
        "recording_ended_at": ended_at,
        "partial_start": interval_start < started_at,
        "source_ids": [source["server_id"] for source in recording["sources"]],
        "late_received": late_received,
        "report": data,
    }
    frame["window_quality"] = {
        source_id: window_quality(frame, source_id, reader_max_age)
        for source_id in frame["source_ids"]
    }
    return frame


def print_replay_frame(frame):
    data = frame["report"]
    print(f"\nВремя воспроизведения {frame['decision_at'].isoformat()}")
    print(f"Окно запросов [{frame['window_start'].isoformat()}, {frame['window_end'].isoformat()})")
    print("Начало окна включено, конец относится к следующему окну.")
    if frame["partial_start"]:
        print(f"Частичная запись первого окна, сбор начался {frame['recording_started_at'].isoformat()}")
    print("Сервер | получено завершённых запросов за окно | снимки соединений | успешных проверок чтения | ошибок чтения")
    for source_id in frame["source_ids"]:
        key = (source_id, frame["window_start"])
        stats = data["window_stats"].get(key)
        completed = stats["request_count"] if stats else 0
        if source_id in data["missing_logs"]:
            completed = "нет данных о получении"
        connections = data["snapshots_by_window"].get(key, "нет снимков")
        successes, errors = reader_check_counts(data, key)
        if successes is None:
            successes, errors = "нет проверок", "нет проверок"
        print(f"{source_id} | {completed} | {connections} | {successes} | {errors}")
        coverage = frame["window_quality"][source_id][1]["log_coverage"]
        coverage_text = {"complete": "подтверждена", "partial": "частичная", "unknown": "неизвестна"}[coverage]
        print(f"{source_id}: полнота журнала {coverage_text}")
        if frame["late_received"][source_id]:
            print(f"{source_id} получил поздние строки для более ранних окон, количество {frame['late_received'][source_id]}")
    print_reader_states(data["readers"], frame["decision_at"], data["reader_max_age"])


def replay_run(run_dir, speed=0, reader_max_age=5):
    if not 0 <= speed < float("inf"):
        raise ValueError("speed должен быть конечным числом >= 0")
    print("Автоматическое воспроизведение, все времена в UTC, шаг 5 секунд.")
    print("Счётчик запросов относится к указанному окну, состояние читателя — к времени воспроизведения.")
    first_decision = None
    count = 0
    last_frame = None
    for frame in replay_frames(run_dir, reader_max_age):
        if first_decision is None:
            first_decision = frame["decision_at"]
            wall_started = monotonic()
        elif speed > 0:
            target = wall_started + (frame["decision_at"] - first_decision).total_seconds() / speed
            remaining = target - monotonic()
            if remaining > 0:
                sleep(remaining)
        print_replay_frame(frame)
        print(flush=True)
        count += 1
        last_frame = frame
    if last_frame is None:
        print("В записи ещё нет завершившихся пятисекундных интервалов.")
    else:
        print(f"Воспроизведение завершено, показано шагов {count}.")
        if last_frame["decision_at"] < last_frame["recording_ended_at"]:
            print(
                f"Остаток времени решений [{last_frame['decision_at'].isoformat()}, "
                f"{last_frame['recording_ended_at'].isoformat()}) короче пяти секунд."
            )
    return count


def main():
    parser = argparse.ArgumentParser(description="Воспроизвести прогон по пятисекундным окнам")
    parser.add_argument("run_dir", type=Path)
    parser.add_argument("--speed", type=float, default=0, help="Скорость воспроизведения, 0 — сразу, 1 — в темпе записи, 2 — вдвое быстрее")
    parser.add_argument("--reader-max-age", type=float, default=5, help="Допустимый возраст последней проверки чтения в секундах")
    args = parser.parse_args()
    try:
        replay_run(args.run_dir, args.speed, args.reader_max_age)
    except (OSError, ValueError, KeyError, IndexError) as error:
        parser.exit(1, f"Не удалось воспроизвести прогон: {error}\n")
    except KeyboardInterrupt:
        parser.exit(130, "Воспроизведение остановлено\n")


if __name__ == "__main__":
    main()
