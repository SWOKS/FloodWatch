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

def count_requests_by_window_server(events):
    window_counts = {}
    for event in events:
        window = window_start(event["event_at"])
        key = (event["server_id"], window)
        window_counts[key] = window_counts.get(key, 0) + 1 
    return window_counts

def count_400_by_window_server(events):
    response_counts = {}
    for event in events:
        if 400 <= event["status"] < 500:
            window = window_start(event["event_at"])
            key = (event["server_id"], window)
            response_counts[key] = response_counts.get(key, 0) + 1
        else:
            window = window_start(event["event_at"])
            key = (event["server_id"], window)
            response_counts[key] = response_counts.get(key, 0) + 0
    return response_counts

def count_500_by_window_server(events):
    response_counts = {}
    for event in events:
        if 500 <= event["status"] < 600:
            window = window_start(event["event_at"])
            key = (event["server_id"], window)
            response_counts[key] = response_counts.get(key, 0) + 1
        else:
            window = window_start(event["event_at"])
            key = (event["server_id"], window)
            response_counts[key] = response_counts.get(key, 0) + 0
    return response_counts

def sum_body_bytes_by_window_server(events):
    body_bytes_sums = {}
    for event in events:
        window = window_start(event["event_at"])
        key = (event["server_id"], window)
        body_bytes_sums[key] = body_bytes_sums.get(key, 0) + event["body_bytes"]
    return body_bytes_sums

def sum_response_time_by_window_server(events):
    response_times = {}
    for event in events:
        window = window_start(event["event_at"])
        key = (event["server_id"], window)
        response_times[key] = response_times.get(key, 0) + event["request_time"]
    return response_times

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

counts_requests = count_requests_by_window_server(events)
counts_400 = count_400_by_window_server(events)
counts_500 = count_500_by_window_server(events)
sum_body_bytes = sum_body_bytes_by_window_server(events)
sum_response_time = sum_response_time_by_window_server(events)

for key in sorted(counts_requests):
    server_id, window = key
    request_count = counts_requests[key]
    rps = request_count / 5
    count_400 = counts_400[key]
    count_500 = counts_500[key]
    body_bytes_sum = sum_body_bytes[key]
    avg_response_time = sum_response_time[key] / request_count if request_count > 0 else 0
    print(f"Server: {server_id} | Window: {window.isoformat()} | Count: {request_count} | RPS: {rps} | 4хх: {count_400} | 5хх: {count_500} | Body Bytes: {body_bytes_sum} | Avg Response Time: {avg_response_time}")

print(f"Total events: {len(events)}")
