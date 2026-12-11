from collections import Counter
from math import isfinite

from floodwatch.core.windows import WINDOW_SIZE, build_window_stats, window_start


FEATURE_SCHEMA = "http_log_window_v1"
FEATURE_NAMES = (
    "request_count",
    "body_bytes_sum",
    "unique_ips",
    "top_ip_share",
    "unique_paths",
    "top_path_share",
    "share_4xx",
    "share_5xx",
    "mean_request_time",
)


def build_window_features(events, server_id, interval_start, decision_at, log_coverage="unknown"):
    if log_coverage not in {"complete", "partial", "unknown"}:
        raise ValueError("log_coverage должен быть complete, partial или unknown")
    if interval_start.tzinfo is None or decision_at.tzinfo is None:
        raise ValueError("Для расчёта признаков нужен часовой пояс")
    if window_start(interval_start) != interval_start:
        raise ValueError("Начало окна должно быть на пятисекундной границе")
    interval_end = interval_start + WINDOW_SIZE
    if decision_at < interval_end:
        raise ValueError("Время решения должно быть не раньше конца окна")

    selected = [
        event for event in events
        if event["server_id"] == server_id
        and event.get("event_kind", "http_request") == "http_request"
        and interval_start <= event["event_at"] < interval_end
        and event["observed_at"] <= decision_at
    ]
    if not selected:
        empty_value = 0 if log_coverage == "complete" else None
        return dict.fromkeys(FEATURE_NAMES, empty_value)

    for event in selected:
        if event["body_bytes"] < 0:
            raise ValueError("Размер ответа должен быть >= 0")
        if not isfinite(event["request_time"]) or event["request_time"] < 0:
            raise ValueError("Длительность запроса должна быть конечной и >= 0")

    stats = build_window_stats(selected)[(server_id, interval_start)]
    count = stats["request_count"]
    ips = Counter(event["client_ip"] for event in selected)
    paths = Counter(event["path"] for event in selected)
    return {
        "request_count": count,
        "body_bytes_sum": stats["body_bytes_sum"],
        "unique_ips": len(ips),
        "top_ip_share": max(ips.values()) / count,
        "unique_paths": len(paths),
        "top_path_share": max(paths.values()) / count,
        "share_4xx": stats["count_4xx"] / count,
        "share_5xx": stats["count_5xx"] / count,
        "mean_request_time": stats["request_time_sum"] / count,
    }
