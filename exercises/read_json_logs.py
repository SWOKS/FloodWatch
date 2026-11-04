from pathlib import Path
import json
from datetime import datetime, timezone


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
            "request_time": float(parse_line["request_time"])
        }
        return event

    except (json.JSONDecodeError, KeyError, TypeError, ValueError):
        return None
        
def window_start(event_at):
    second_start = event_at.second // 5 * 5
    return event_at.replace(second=second_start, microsecond=0)

log_directory = Path(__file__).parent.parent / "data" / "lab" / "two-sources-001"

def count_requests_by_window(events):
    window_counts = {}
    for event in events:
        window = window_start(event["event_at"])
        key = (event["server_id"], window)
        window_counts[key] = window_counts.get(key, 0) + 1 
    return window_counts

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

counts = count_requests_by_window(events)
for key in sorted(counts):
    server_id, window = key
    request_count = counts[key]
    rps = request_count / 5
    print(f"Server: {server_id} | Window: {window.isoformat()} | Count: {request_count} | RPS: {rps}")

print(f"Total events: {len(events)}")
