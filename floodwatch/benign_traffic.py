"""Record independently labelled, benign requests on the local Nginx."""

import argparse
import http.client
import json
from datetime import datetime, timedelta, timezone
from os import fstat
from pathlib import Path
import re
import signal
import sys
import time
from urllib.parse import urlencode
from uuid import uuid4

from .nginx import LOGS, PORT as NGINX_PORT, SOURCE
from .replay import DEFAULT_RUNS_DIR
from floodwatch.core.feature_export import feature_rows


HOST = "127.0.0.1"
LIVE_API = "/api/v1/live"
ACCESS_LOG = LOGS / "access.jsonl"
WINDOW = timedelta(seconds=5)


def utc_now():
    return datetime.now(timezone.utc)


def api_request(port, method="GET", suffix=""):
    connection = http.client.HTTPConnection(HOST, port, timeout=10)
    try:
        connection.request(method, LIVE_API + suffix)
        response = connection.getresponse()
        content = response.read()
        if not 200 <= response.status < 300:
            raise RuntimeError(f"API наблюдения вернул {response.status}: {content.decode(errors='replace')}")
        return json.loads(content)
    finally:
        connection.close()


def request_page(request_id=None):
    connection = http.client.HTTPConnection(HOST, NGINX_PORT, timeout=3)
    try:
        path = "/" if request_id else "/_status"
        headers = {"X-FloodWatch-Request-Id": request_id} if request_id else {}
        connection.request("GET", path, headers=headers)
        response = connection.getresponse()
        if response.status != 200:
            raise RuntimeError(f"Локальная страница Nginx вернула {response.status}")
        response.read(64 * 1024)
    finally:
        connection.close()


def write_row(file, row):
    file.write(json.dumps(row, ensure_ascii=False) + "\n")
    file.flush()


def send_requests(api_port, run_id, duration, journal):
    starts = {}
    start = time.monotonic()
    end = start + duration
    next_check = start + 5
    next_send = start + 2
    # Leave a drain interval before asking the observer to finish.
    while next_send < end - 3:
        time.sleep(max(0, next_send - time.monotonic()))
        now = time.monotonic()
        if now >= next_check:
            current = api_request(api_port)
            if current.get("run_id") != run_id or current.get("state") != "running":
                raise RuntimeError("Запущенное наблюдение больше не активно")
            next_check = time.monotonic() + 5
        now = time.monotonic()
        if now >= end - 3:
            break
        phase = (now - start) % 60
        surge = 15 <= phase < 20
        request_id = str(uuid4())
        requested_at = utc_now()
        write_row(journal, {
            "kind": "request_started", "run_id": run_id, "server_id": SOURCE,
            "request_id": request_id, "requested_at": requested_at.isoformat(),
            "traffic_class": "normal", "traffic_kind": "legitimate_surge" if surge else "background",
        })
        request_page(request_id)
        starts[request_id] = requested_at
        next_send = time.monotonic() + (0.5 if surge else 2)
    time.sleep(max(0, end - time.monotonic()))
    return starts


def verified_request_ids(observations_path, access_log):
    seen = set()
    previous_end = None
    with observations_path.open(encoding="utf-8") as observations, access_log.open("rb") as physical:
        info = fstat(physical.fileno())
        file_id = [info.st_dev, info.st_ino]
        for line in observations:
            record = json.loads(line)
            if record.get("server_id") != SOURCE or record.get("file_id") != file_id:
                raise RuntimeError("Запись наблюдения относится к другому файлу или источнику")
            raw = record["raw_line"]
            data = (raw + "\n").encode("utf-8")
            start, end = record["offset_start"], record["offset_end"]
            if (start < 0 or end - start != len(data)
                    or previous_end is not None and start != previous_end):
                raise RuntimeError("Нарушена непрерывность строк наблюдения")
            physical.seek(start)
            if physical.read(len(data)) != data:
                raise RuntimeError("Строка наблюдения расходится с исходным журналом Nginx")
            previous_end = end
            event = json.loads(raw)
            if event.get("event_kind") == "log_probe":
                continue
            request_id = event.get("client_request_id")
            if not request_id or request_id in seen:
                raise RuntimeError("В access.log отсутствует ID запроса либо найден повтор")
            seen.add(request_id)
    return seen

def write_labels(directory, run_id, started_at, ended_at):
    count = 0
    path = directory / "scenario_labels.jsonl"
    temporary = path.with_suffix(".jsonl.tmp")
    with temporary.open("w", encoding="utf-8") as file:
        for row in feature_rows(directory):
            if row["server_id"] != SOURCE or row["data_quality"]["log_coverage"] != "complete":
                continue
            start = datetime.fromisoformat(row["window_start"])
            end = datetime.fromisoformat(row["window_end"])
            if start < started_at or end > ended_at or end - start != WINDOW:
                continue
            write_row(file, {
                "run_id": run_id, "server_id": SOURCE,
                "window_start": start.isoformat(), "window_end": end.isoformat(),
                "label_source": "client_request_starts", "label_complete": True, "attack": 0,
            })
            count += 1
    temporary.replace(path)
    return count


def verify_recording(directory, access_log, run_id, starts):
    manifest = json.loads((directory / "run.json").read_text(encoding="utf-8"))
    if (manifest.get("run_id") != run_id or manifest.get("state") != "complete"
            or manifest.get("origin") != "local_nginx"):
        raise RuntimeError("Наблюдение не завершено либо имеет неверное происхождение")
    sources = manifest["sources"]
    if len(sources) != 1 or sources[0]["server_id"] != SOURCE:
        raise RuntimeError("В записи указан неожиданный источник")
    started_at = datetime.fromisoformat(manifest["started_at"])
    ended_at = datetime.fromisoformat(manifest["ended_at"])
    if not starts or any(not started_at <= when < ended_at for when in starts.values()):
        raise RuntimeError("Начала запросов отсутствуют либо выходят за границы сеанса")
    observed_file = directory / sources[0]["directory"] / "access_observed.jsonl"
    observed = verified_request_ids(observed_file, access_log)
    if observed != starts.keys():
        raise RuntimeError(f"Не совпали клиентские ID: клиент {len(starts)}, проверенный журнал {len(observed)}")
    label_count = write_labels(directory, run_id, started_at, ended_at)
    validation = {
        "all_request_ids_matched": True, "observations_match_access_logs": True,
        "requests": len(starts), "source_request_counts": {SOURCE: len(starts)},
        "traffic_class_counts": {"normal": len(starts)},
    }
    temporary = directory / "recording_validation.json.tmp"
    temporary.write_text(json.dumps(validation, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    temporary.replace(directory / "recording_validation.json")
    return {"run_id": run_id, "directory": str(directory), "verified_requests": len(starts),
            "labelled_windows": label_count, "labelled_hours": label_count * 5 / 3600}


def record(args):
    # Check the only traffic destination before taking ownership of observation.
    request_page()
    run = api_request(args.api_port, method="POST", suffix="/start")
    run_id = run.get("run_id")
    if not isinstance(run_id, str) or re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]*", run_id) is None:
        raise RuntimeError("API не вернул допустимый ID наблюдения")
    directory = args.runs_dir.resolve() / run_id
    try:
        if run.get("state") != "running" or not directory.is_dir():
            raise RuntimeError(f"API не запустил наблюдение в {directory}")
        print(f"Запущен {run_id}, длительность {args.seconds} с", file=sys.stderr, flush=True)
        with (directory / "scenario_requests.jsonl").open("x", encoding="utf-8") as journal:
            starts = send_requests(args.api_port, run_id, args.seconds, journal)
    finally:
        try:
            api_request(args.api_port, method="POST", suffix="/stop?" + urlencode({"run_id": run_id}))
        except (OSError, ValueError, RuntimeError) as exc:
            print(f"Не удалось подтвердить остановку {run_id}: {exc}", file=sys.stderr)
            raise
    return verify_recording(directory, args.access_log, run_id, starts)


def bounded_int(name, lower, upper):
    def parse(value):
        try:
            result = int(value)
        except ValueError as exc:
            raise argparse.ArgumentTypeError(f"{name} должно быть целым числом") from exc
        if not lower <= result <= upper:
            raise argparse.ArgumentTypeError(f"Параметр «{name}» должен быть от {lower} до {upper}")
        return result
    return parse


def interrupt(_signal, _frame):
    raise KeyboardInterrupt


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--api-port", type=bounded_int("порт API", 1024, 65535), default=8767)
    parser.add_argument("--seconds", type=bounded_int("длительность", 15, 4 * 3600), default=70)
    parser.add_argument("--runs-dir", type=Path, default=DEFAULT_RUNS_DIR)
    parser.add_argument("--access-log", type=Path, default=ACCESS_LOG)
    args = parser.parse_args()
    signal.signal(signal.SIGTERM, interrupt)
    try:
        print(json.dumps(record(args), ensure_ascii=False))
    except KeyboardInterrupt:
        print("Запись прервана", file=sys.stderr)
        return 130
    except (OSError, ValueError, RuntimeError, KeyError) as exc:
        print(f"Запись не подтверждена: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
