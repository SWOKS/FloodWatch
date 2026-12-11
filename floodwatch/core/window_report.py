from floodwatch.core import windows
import json
import argparse
from datetime import datetime, timezone
from pathlib import Path

from floodwatch.core.recordings import LAB_DIR, load_run

def parse_status(raw_status):
    lines = raw_status.splitlines()
    active_connections = int(lines[0].split(":")[1].strip())
    parts = lines[-1].split()
    reading = int(parts[1])
    writing = int(parts[3])
    waiting = int(parts[5])
    return {
        "active": active_connections,
        "reading": reading,
        "writing": writing,
        "waiting": waiting,
    }

def parse_report_time(value, field_name):
    if not isinstance(value, str):
        raise ValueError(f"{field_name} должен быть строкой с датой и временем")
    moment = datetime.fromisoformat(value)
    if moment.tzinfo is None:
        raise ValueError(f"У {field_name} должен быть часовой пояс")
    return moment.astimezone(timezone.utc)


def load_reader_checks(source_id, directory, decision_at, lines=None):
    path = directory / "access_reader_status.jsonl"
    if lines is None:
        lines = read_optional_lines(path)
        if lines is None:
            return None

    checks = []
    for line in lines:
        check = json.loads(line)
        if not isinstance(check, dict):
            raise ValueError(f"Ожидался объект JSON в {path}")
        observed_at = parse_report_time(check["observed_at"], "observed_at")
        if observed_at > decision_at:
            continue
        if check["server_id"] != source_id:
            raise ValueError(f"Другой server_id в {path}")
        if not isinstance(check["ok"], bool):
            raise ValueError(f"ok должен быть логическим значением в {path}")
        if type(check["lines_read"]) is not int or check["lines_read"] < 0:
            raise ValueError(f"lines_read должен быть целым числом >= 0 в {path}")
        error = check.get("error")
        if error is not None and not isinstance(error, str):
            raise ValueError(f"error должен быть строкой или null в {path}")
        checks.append({**check, "observed_at": observed_at})
    return checks


def reader_state_at(checks, decision_at, max_age):
    if checks is None:
        return "нет файла проверок", None, None
    if not checks:
        return "нет проверок к этому времени", None, None

    latest = max(checks, key=lambda check: check["observed_at"])
    age = (decision_at - latest["observed_at"]).total_seconds()
    state = "последнее чтение успешно" if latest["ok"] else "ошибка чтения"
    if age > max_age:
        state += ", проверка устарела"
    return state, latest, age


def print_reader_states(readers, decision_at, max_age):
    print(f"Читатель на момент отчёта (допустимый возраст проверки до {max_age:g} с)")
    print("Сервер | результат последнего чтения | последняя проверка (UTC) | секунд после проверки | строк за последнюю проверку | ошибка")
    for source_id, checks in sorted(readers.items()):
        state, latest, age = reader_state_at(checks, decision_at, max_age)
        if latest is None:
            print(f"{source_id} | {state} | — | — | — | —")
            continue
        error = latest.get("error") or "—"
        print(
            f"{source_id} | {state} | {latest['observed_at'].isoformat()} | "
            f"{age:.3f} | {latest['lines_read']} | {error}"
        )


def read_optional_lines(path):
    if not path.exists():
        return None
    with path.open(encoding="utf-8") as file:
        return list(file)


def load_report_data(sources, observed=False):
    access_filename = "access_observed.jsonl" if observed else "access.jsonl"
    recording = {"observed": observed, "sources": []}
    for source_id, directory in sources:
        recording["sources"].append({
            "server_id": source_id,
            "directory": directory,
            "access_lines": read_optional_lines(directory / access_filename),
            "snapshot_lines": read_optional_lines(directory / "status.jsonl"),
            "reader_lines": read_optional_lines(directory / "access_reader_status.jsonl") if observed else None,
            "probe_lines": read_optional_lines(directory / "log_probes.jsonl") if observed else None,
            "producer_status_lines": read_optional_lines(directory / "producer_reader_status.jsonl") if observed else None,
        })
    return recording


def build_report(recording, decision_at=None, reader_max_age=5):
    as_of = decision_at is not None
    if recording["observed"] != as_of:
        raise ValueError("Для отчёта на заданный момент нужны записи с временем получения")
    if not 0 < reader_max_age < float("inf"):
        raise ValueError("reader_max_age должен быть конечным числом > 0")
    if as_of:
        if decision_at.tzinfo is None:
            raise ValueError("У decision_at должен быть часовой пояс")
        decision_at = decision_at.astimezone(timezone.utc)
    access_filename = "access_observed.jsonl" if as_of else "access.jsonl"
    missing_log_message = "нет данных о получении" if as_of else "нет журнала"
    events = []
    snapshots_by_window = {}
    readers = {}
    reader_checks_by_window = {}
    missing_logs = set()
    status_errors = []
    unparsed_events = []
    control_events = []
    for source in recording["sources"]:
        source_id = source["server_id"]
        directory = source["directory"]
        if as_of:
            checks = None
            if source["reader_lines"] is not None:
                checks = load_reader_checks(source_id, directory, decision_at, source["reader_lines"])
            readers[source_id] = checks
            for check in checks or []:
                key = (source_id, windows.window_start(check["observed_at"]))
                reader_checks_by_window.setdefault(key, []).append(check)
        access_log_path = directory / access_filename
        status_log_path = directory / "status.jsonl"
        if source["access_lines"] is not None:
            for line in source["access_lines"]:
                if as_of:
                    observation = json.loads(line)
                    if not isinstance(observation, dict):
                        raise ValueError(f"Ожидался объект JSON в {access_log_path}")
                    observed_at = parse_report_time(observation["observed_at"], "observed_at")
                    if observed_at > decision_at:
                        continue
                    if observation["server_id"] != source_id:
                        raise ValueError(f"Другой server_id в {access_log_path}")
                    line = observation["raw_line"]
                    if not isinstance(line, str):
                        raise ValueError(f"raw_line должен быть строкой в {access_log_path}")
                event = windows.parse_log_line(line)
                if event is not None:
                    if event["server_id"] != source_id:
                        raise ValueError(f"Другой server_id в {access_log_path}")
                    if as_of:
                        event["observed_at"] = observed_at
                    if event.get("event_kind") == "log_probe":
                        control_events.append(event)
                    else:
                        events.append(event)
                else:
                    unparsed_events.append({
                        "server_id": source_id,
                        "observed_at": observed_at if as_of else None,
                    })
        else:
            missing_logs.add(source_id)

        for line in source["snapshot_lines"] or []:
            snapshot = json.loads(line)
            observed_at = parse_report_time(snapshot["observed_at"], "observed_at")
            if as_of and observed_at > decision_at:
                continue
            if snapshot.get("server_id", source_id) != source_id:
                raise ValueError(f"Другой server_id в {status_log_path}")

            window = windows.window_start(observed_at)
            key = (source_id, window)

            if key not in snapshots_by_window:
                snapshots_by_window[key] = []

            if snapshot.get("ok", True):
                status = parse_status(snapshot["raw_status"])
                active = status["active"]
            else:
                status_errors.append(f"Ошибка при получении статуса от {source_id}: {snapshot.get('error', 'неизвестная ошибка')}")
                active = None

            snapshots_by_window[key].append(active)

    window_stats = windows.build_window_stats(events)
    all_windows = set(snapshots_by_window) | set(window_stats) | set(reader_checks_by_window)
    return {
        "decision_at": decision_at,
        "reader_max_age": reader_max_age,
        "readers": readers,
        "reader_checks_by_window": reader_checks_by_window,
        "window_stats": window_stats,
        "snapshots_by_window": snapshots_by_window,
        "all_windows": all_windows,
        "missing_logs": missing_logs,
        "missing_log_message": missing_log_message,
        "status_errors": status_errors,
        "events": events,
        "unparsed_events": unparsed_events,
        "control_events": control_events,
    }


def reader_check_counts(data, key):
    checks = data["reader_checks_by_window"].get(key)
    if not checks:
        return None, None
    successes = sum(check["ok"] for check in checks)
    return successes, len(checks) - successes


def print_report(sources, decision_at=None, reader_max_age=5):
    recording = load_report_data(sources, observed=decision_at is not None)
    data = build_report(recording, decision_at, reader_max_age)
    decision_at = data["decision_at"]
    as_of = decision_at is not None
    all_windows = data["all_windows"]
    missing_logs = data["missing_logs"]
    missing_log_message = data["missing_log_message"]
    for error in data["status_errors"]:
        print(error)
    if as_of:
        print(f"Данные, полученные к {decision_at.isoformat()}")
        print_reader_states(data["readers"], decision_at, reader_max_age)
        print("Окна событий")
        print("Сервер | начало окна (UTC) | снимки | получено завершённых запросов | успешных проверок чтения | ошибок чтения")
        sources_with_windows = {server_id for server_id, _ in all_windows}
        for server_id in sorted(missing_logs - sources_with_windows):
            print(f"{server_id} | — | — | {missing_log_message} | нет проверок | нет проверок")
        if not all_windows and not missing_logs:
            print("К заданному моменту записей нет")
    elif not all_windows:
        print("В выбранных файлах пока нет записей")
    for server_id, window in sorted(all_windows):
        key = (server_id, window)
        window_stat = data["window_stats"].get(key)
        connections = data["snapshots_by_window"].get(key, "нет снимков")
        completed = window_stat["request_count"] if window_stat else 0
        if server_id in missing_logs:
            completed = missing_log_message
        row = f"{server_id} | {window} | {connections} | {completed}"
        if as_of:
            successes, errors = reader_check_counts(data, key)
            if successes is None:
                row += " | нет проверок | нет проверок"
            else:
                row += f" | {successes} | {errors}"
        print(row)


def main():
    parser = argparse.ArgumentParser(description="Построить отчёт из папки прогона")
    parser.add_argument("run_dir", nargs="?", type=Path)
    parser.add_argument("--at", help="Показать данные, полученные к заданному моменту ISO 8601 с часовым поясом")
    parser.add_argument(
        "--reader-max-age", type=float, default=5,
        help="Допустимый возраст последней проверки чтения в секундах (по умолчанию 5)",
    )
    args = parser.parse_args()
    try:
        decision_at = parse_report_time(args.at, "--at") if args.at is not None else None
        if args.run_dir is not None:
            run_dir, manifest = load_run(args.run_dir)
            if manifest["state"] != "complete":
                print(f"Состояние прогона: {manifest['state']}")
            sources = [
                (source["server_id"], run_dir / source["directory"])
                for source in manifest["sources"]
            ]
        else:
            sources = [
                ("lab-nginx-pilot", LAB_DIR / "slow-pilot-001"),
                ("lab-nginx-2", LAB_DIR / "two-sources-001/server-2"),
            ]
        print_report(sources, decision_at, args.reader_max_age)
    except (OSError, ValueError, KeyError, IndexError) as error:
        parser.exit(1, f"Не удалось построить отчёт: {error}\n")


if __name__ == "__main__":
    main()
