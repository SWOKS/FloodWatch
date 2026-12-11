from pathlib import Path
import json
from datetime import datetime, timezone, timedelta

WINDOW_SIZE = timedelta(seconds=5)

def parse_log_line(line):
    if not line.strip():
        return None

    try:
        parse_line = json.loads(line)

        moment = datetime.fromisoformat(parse_line["event_at"])
        if moment.tzinfo is None:
            return None

        event = {
            "server_id": parse_line["server_id"],
            "event_at": moment.astimezone(timezone.utc),
            "client_ip": parse_line["client_ip"],
            "method": parse_line["method"],
            "path": parse_line["path"].split("?")[0],
            "status": int(parse_line["status"]),
            "body_bytes": int(parse_line["body_bytes"]),
            "request_time": float(parse_line["request_time"]),
        }
        for field in ("event_kind", "source_pid", "source_generation", "probe_id"):
            if field in parse_line:
                event[field] = parse_line[field]
        if event.get("event_kind", "http_request") not in {"http_request", "log_probe"}:
            return None
        return event

    except (json.JSONDecodeError, KeyError, TypeError, ValueError):
        return None


def window_start(event_at):
    second_start = event_at.second // 5 * 5
    return event_at.replace(second=second_start, microsecond=0)


def build_window_stats(events):
    window_stats = {}
    for event in events:
        if event.get("event_kind") == "log_probe":
            continue
        key = (event["server_id"], window_start(event["event_at"]))
        if key not in window_stats:
            window_stats[key] = {
                "request_count": 0,
                "count_4xx": 0,
                "count_5xx": 0,
                "body_bytes_sum": 0,
                "request_time_sum": 0.0,
            }
        window_stats[key]["request_count"] += 1
        if 400 <= event["status"] < 500:
            window_stats[key]["count_4xx"] += 1
        elif 500 <= event["status"] < 600:
            window_stats[key]["count_5xx"] += 1
        window_stats[key]["body_bytes_sum"] += event["body_bytes"]
        window_stats[key]["request_time_sum"] += event["request_time"]
    return window_stats

def build_history(window_stats, server_id, decision_at):
    history = []
    for i in range(1, 13):
        temp = decision_at - timedelta(seconds=5) * i
        window = window_start(temp)
        key = (server_id, window)
        stats = window_stats.get(key)
        history.append((window, stats))
    history.sort(key=lambda x: x[0])
    return history

def fill_idle_windows(history, healthy_window_starts):
    filled_history = []
    for window, stats in history:
        if stats is None and window in healthy_window_starts:
            stats = {
                "request_count": 0,
                "count_4xx": 0,
                "count_5xx": 0,
                "body_bytes_sum": 0,
                "request_time_sum": 0.0,
            }
        filled_history.append((window, stats))
    return filled_history

def main():
    log_directory = Path(__file__).resolve().parents[2] / "data" / "lab" / "two-sources-001"
    log_files = sorted(log_directory.rglob("access.jsonl"))

    if not log_files:
        raise FileNotFoundError(f"No access.jsonl files found in {log_directory}")

    events = []
    for log_file_path in log_files:
        with open(log_file_path, "r", encoding="utf-8") as f:
            for line in f:
                event = parse_log_line(line)
                if event is not None:
                    events.append(event)

    window_stats = build_window_stats(events)

    for key in sorted(window_stats.keys()):
        server_id, window = key
        stats = window_stats[key]
        request_count = stats["request_count"]
        rps = request_count / 5
        count_4xx = stats["count_4xx"]
        count_5xx = stats["count_5xx"]
        body_bytes_sum = stats["body_bytes_sum"]
        avg_response_time = stats["request_time_sum"] / request_count if request_count > 0 else 0
        print(f"Server: {server_id} | Window: {window.isoformat()} | Count: {request_count} | RPS: {rps} | 4xx: {count_4xx} | 5xx: {count_5xx} | Body Bytes: {body_bytes_sum} | Avg Response Time: {avg_response_time}")

    print(f"Total events: {len(events)}")

if __name__ == "__main__":
    main()
