"""Causal completeness evidence for the bounded, single-worker laboratory profile.

Not a generic watermark for arbitrary Nginx installations: the profile has one
worker, synchronous unbuffered writes to fixed files, no reload/rotation, and a
shared host clock. A marker from one of several workers would not fence the rest.
"""
import hashlib
import json
import re
from datetime import datetime, timezone
from floodwatch.core.windows import parse_log_line


PROFILE = "single_worker_unbuffered_v1"
PROBE_PATH = "/_floodwatch_probe"
DECISION_DELAY_SECONDS = 2
NGINX_COMMAND = [
    "/bin/sh", "-ec",
    'generation=$(cat /proc/sys/kernel/random/uuid); '
    'sed "s/\\\"source_generation\\\":\\\"__GENERATION__\\\"/\\\"source_generation\\\":\\\"$generation\\\"/g" '
    '/etc/nginx/floodwatch.conf > /tmp/floodwatch.conf; '
    "exec nginx -c /tmp/floodwatch.conf -g 'daemon off;'",
]


def nginx_config(server_id):
    if re.fullmatch(r"[A-Za-z0-9_-]+", server_id) is None:
        raise ValueError("Недопустимый server_id для конфигурации Nginx")
    return '''worker_processes 1;
error_log /var/log/floodwatch/error.log warn;
events { worker_connections 1024; }
http {
    include /etc/nginx/mime.types;
    default_type application/octet-stream;
    map $uri $fw_event_kind {
        default http_request;
        /_floodwatch_probe log_probe;
    }
    log_format floodwatch_json escape=json
        '{"server_id":"SERVER_ID","event_at":"$time_iso8601","client_ip":"$remote_addr","method":"$request_method","path":"$request_uri","status":$status,"body_bytes":$body_bytes_sent,"request_time":$request_time,"client_request_id":"$http_x_floodwatch_request_id","event_kind":"$fw_event_kind","source_pid":"$pid","source_generation":"__GENERATION__","probe_id":"$http_x_floodwatch_probe_id"}';
    server {
        listen 80;
        server_name SERVER_ID;
        access_log /var/log/floodwatch/access.jsonl floodwatch_json;
        log_not_found off;
        location / { root /usr/share/nginx/html; index index.html; }
        location = /_status { stub_status; access_log off; }
        location = /_floodwatch_probe { return 204; }
    }
}
'''.replace("SERVER_ID", server_id)


def config_digest(server_id):
    return hashlib.sha256(nginx_config(server_id).encode()).hexdigest()


def valid_profile(source, directory):
    profile = source.get("coverage_profile")
    if not isinstance(profile, dict) or profile.get("name") != PROFILE:
        return None
    path = directory / "nginx-main.conf"
    if not path.exists() or path.read_text() != nginx_config(source["server_id"]):
        return None
    if profile.get("config_sha256") != config_digest(source["server_id"]):
        return None
    return profile


def moment(value):
    result = datetime.fromisoformat(value)
    if result.tzinfo is None:
        raise ValueError("В свидетельствах полноты нужен часовой пояс")
    return result.astimezone(timezone.utc)


def known_records(lines, server_id, decision_at):
    records = []
    for line in lines or []:
        record = json.loads(line)
        observed = moment(record["observed_at"])
        if observed > decision_at:
            continue
        if record["server_id"] != server_id:
            raise ValueError("Чужой server_id в свидетельствах полноты")
        records.append({**record, "observed_at": observed})
    return records


def coverage_at(source, profile, interval_start, interval_end, decision_at):
    """Use only evidence received by decision_at; post-run audits are never read."""
    def result(state, issue, evidence=None):
        return state, ([issue] if issue else []), evidence

    if profile is None:
        return result("unknown", "end_to_end_log_coverage_unconfirmed")
    if moment(profile["verified_at"]) > interval_start:
        return result("partial", "profile_not_verified_before_window")
    server_id = source["server_id"]
    observations = known_records(source["access_lines"], server_id, decision_at)
    probes = known_records(source["probe_lines"], server_id, decision_at)
    successful_ids = {probe["probe_id"] for probe in probes if probe["ok"]}
    marked = []
    for observation in observations:
        try:
            event = json.loads(observation["raw_line"])
            if not isinstance(event, dict):
                continue
            if (event.get("event_kind") == "log_probe" and event.get("probe_id") in successful_ids
                    and event["path"] == PROBE_PATH and event["status"] == 204):
                marked.append({**observation, "event": event, "event_at": moment(event["event_at"])})
        except (ValueError, KeyError, TypeError):
            continue
    # Strict < at the beginning: a marker in the first second can follow requests
    # from that same second. The end marker must already be in the next window.
    before = [record for record in marked if record["event_at"] < interval_start]
    after = [record for record in marked if record["event_at"] >= interval_end]
    if not before or not after:
        return result("unknown", "window_not_bracketed_by_received_probes")
    first = max(before, key=lambda record: record["observed_at"])
    last = min(after, key=lambda record: record["observed_at"])
    if any(not probe["ok"] and moment(probe["attempted_at"]) >= first["observed_at"]
           and moment(probe["attempted_at"]) <= last["observed_at"] for probe in probes):
        return result("partial", "log_probe_failed_between_fences")
    file_id = first.get("file_id")
    pid = first["event"].get("source_pid")
    generation = first["event"].get("source_generation")
    if (not file_id or not pid or not generation or generation == "__GENERATION__"
            or last.get("file_id") != file_id or last["event"].get("source_pid") != pid
            or last["event"].get("source_generation") != generation):
        return result("partial", "log_file_or_worker_changed")
    cursor = first.get("offset_start")
    end_cursor = last.get("offset_end")
    if type(cursor) is not int or type(end_cursor) is not int or end_cursor <= cursor:
        return result("unknown", "missing_log_positions")
    previous_time = first["event_at"]
    # Byte continuity proves that no full record between the fences was skipped
    # by the reader or dropped from its observation journal.
    for record in observations:
        offset = record.get("offset_start")
        if record.get("file_id") != file_id or type(offset) is not int or not first["offset_start"] <= offset < end_cursor:
            continue
        if offset != cursor or type(record.get("offset_end")) is not int or record["offset_end"] <= cursor:
            return result("partial", "noncontinuous_log_positions")
        cursor = record["offset_end"]
        try:
            event = json.loads(record["raw_line"])
            if not isinstance(event, dict):
                return result("partial", "unparsed_log_line_between_probes")
            event_time = moment(event["event_at"])
            if (event.get("source_pid") != pid or event.get("source_generation") != generation or event_time < previous_time
                    or event["server_id"] != server_id or event_time > record["observed_at"]):
                return result("partial", "worker_or_clock_changed")
            # A malformed business row cannot be silently counted as no request.
            if parse_log_line(record["raw_line"]) is None:
                return result("partial", "unparsed_log_line_between_probes")
            previous_time = event_time
        except (ValueError, KeyError, TypeError):
            return result("partial", "unparsed_log_line_between_probes")
    if cursor != end_cursor:
        return result("partial", "noncontinuous_log_positions")

    readers = known_records(source["reader_lines"], server_id, decision_at)
    checks = [check for check in readers if first["observed_at"] <= check["observed_at"] <= decision_at]
    if not checks or not any(check["observed_at"] >= last["observed_at"] for check in checks):
        return result("unknown", "no_read_check_after_end_probe")
    if any(not check["ok"] or not check.get("identity_ok") or check.get("partial_line")
           or check.get("file_id") != file_id for check in checks):
        return result("partial", "read_gap_or_incomplete_line")

    # An access-log write can fail and a later probe can succeed. Therefore also
    # bracket the Nginx error journal, where such failures are reported.
    errors = known_records(source["producer_status_lines"], server_id, decision_at)
    before_errors = [check for check in errors if check["observed_at"] <= interval_start]
    after_errors = [check for check in errors if check["observed_at"] >= last["observed_at"]]
    if not before_errors or not after_errors:
        return result("unknown", "producer_error_journal_not_bracketed")
    error_start = max(before_errors, key=lambda check: check["observed_at"])
    error_end = min(after_errors, key=lambda check: check["observed_at"])
    span = [check for check in errors if error_start["observed_at"] <= check["observed_at"] <= error_end["observed_at"]]
    if any(not check["ok"] or not check.get("identity_ok") or check.get("partial_line")
           or check.get("file_id") != error_start.get("file_id") for check in span):
        return result("partial", "producer_error_journal_read_gap")
    if error_start.get("offset_end") is None or error_start["offset_end"] != error_end.get("offset_end"):
        return result("partial", "nginx_reported_errors")
    return result("complete", None, {
        "profile": PROFILE, "worker_pid": pid, "source_generation": generation, "file_id": file_id,
        "start_probe_id": first["event"]["probe_id"], "end_probe_id": last["event"]["probe_id"],
        "end_probe_event_at": last["event_at"].isoformat(),
        "end_probe_received_at": last["observed_at"].isoformat(),
        "producer_checked_at": error_end["observed_at"].isoformat(),
    })
