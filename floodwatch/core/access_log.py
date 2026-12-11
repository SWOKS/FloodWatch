import json
import os
import time
from floodwatch.core.recordings import utc_now

def save_reader_status(server_id, status_path, ok, lines_read, error=None, **details):
    snapshot = {
        "server_id": server_id,
        "observed_at": utc_now(),
        "ok": ok,
        "lines_read": lines_read,
        "error": error,
        **details,
    }
    with open(status_path, "a", encoding="utf-8") as file:
        file.write(json.dumps(snapshot) + "\n")

def collect_access_once(server_id, input_file, output_file, status_path, audit=False):
    lines_read = 0
    details = {}
    if audit:
        try:
            stat = os.fstat(input_file.fileno())
            file_id = [stat.st_dev, stat.st_ino]
            details = {"file_id": file_id, "offset_start": input_file.tell()}
        except OSError as exc:
            save_reader_status(server_id, status_path, False, 0, error=str(exc))
            return False
    while True:
        try:
            position = input_file.tell()
            line = input_file.readline()
            if '\n' not in line or line == '':
                input_file.seek(position)
                details["partial_line"] = bool(line)
                break
        except (OSError, UnicodeError) as e:
            save_reader_status(server_id, status_path, False, lines_read, error=str(e))
            return False
        
        observed_at = utc_now()
        output_line = {
            "server_id": server_id,
            "observed_at": observed_at,
            "raw_line": line.rstrip("\n"),
        }
        if audit:
            output_line.update(file_id=file_id, offset_start=position, offset_end=input_file.tell())
        output_file.write(json.dumps(output_line) + "\n")
        output_file.flush()
        lines_read += 1
    if audit:
        try:
            current = os.stat(input_file.name)
        except OSError as exc:
            save_reader_status(server_id, status_path, False, lines_read, error=str(exc))
            return False
        details.update(
            offset_end=input_file.tell(),
            identity_ok=[current.st_dev, current.st_ino] == file_id and current.st_size >= input_file.tell(),
        )
    save_reader_status(server_id, status_path, ok=True, lines_read=lines_read, **details)
    return True

def collect_access_lines(server_id, input_path, output_path, status_path, polls=25, interval=1):
    try:
        input_file = open(input_path, "r", encoding="utf-8")
    except OSError as e:
        save_reader_status(server_id, status_path, False, 0, error=str(e))
        return

    with input_file, open(output_path, "a", encoding="utf-8") as output_file:
        for _ in range(polls):
            ok = collect_access_once(server_id, input_file, output_file, status_path)
            if not ok:
                return
            time.sleep(interval)              
