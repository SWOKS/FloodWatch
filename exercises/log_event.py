from pathlib import Path

def parse_log_line(line):
    parts = line.split()
    event = {
        "client_ip": parts[0],
        "method": parts[5][1:],
        "path": parts[6],
        "status_code": int(parts[8]),
        "body_bytes": int(parts[9])
    }
    return event

log_file_path = Path(__file__).parent / "nginx_logs.log"
with open(log_file_path, "r") as f:
    events = []
    for line in f:
        event = parse_log_line(line)
        events.append(event)
        print(event)