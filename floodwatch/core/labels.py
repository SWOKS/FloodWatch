from collections import Counter
from floodwatch.core.window_report import parse_report_time
from floodwatch.core.windows import WINDOW_SIZE, window_start


def label_windows(requests, source_ids, started_at, ended_at, run_id, complete):
    if started_at.tzinfo is None or ended_at.tzinfo is None or ended_at < started_at:
        raise ValueError("Границы меток должны иметь часовой пояс и правильный порядок")
    timed_requests = []
    for request in requests:
        if request["traffic_class"] not in {"normal", "attack"} or request["server_id"] not in source_ids:
            raise ValueError("Неизвестный класс трафика или сервер")
        timed_requests.append((parse_report_time(request["requested_at"], "requested_at"), request))
    decision_at = window_start(started_at) + WINDOW_SIZE
    while decision_at <= ended_at:
        interval_start = decision_at - WINDOW_SIZE
        counts = Counter(
            (request["server_id"], request["traffic_class"])
            for requested_at, request in timed_requests
            if interval_start <= requested_at < decision_at
        )
        for source_id in source_ids:
            attack_count = counts[(source_id, "attack")]
            yield {
                "run_id": run_id, "server_id": source_id,
                "window_start": interval_start.isoformat(),
                "window_end": decision_at.isoformat(),
                "attack": int(attack_count > 0) if complete else None,
                "normal_sends": counts[(source_id, "normal")],
                "attack_sends": attack_count,
                "label_complete": complete,
                "label_source": "client_request_starts",
            }
        decision_at += WINDOW_SIZE


def validate_requests(client_events, access_events, client_ips):
    starts = {}
    finishes = {}
    for event in client_events:
        if event["kind"] not in {"request_started", "request_finished"}:
            continue
        records = starts if event["kind"] == "request_started" else finishes
        request_id = event["request_id"]
        if request_id in records:
            raise ValueError(f"Повтор request_id в журнале клиента: {request_id}")
        records[request_id] = event
    if not starts or starts.keys() != finishes.keys():
        raise ValueError("Начала и завершения клиентских запросов не совпали")
    logged = {}
    for event in access_events:
        request_id = event.get("client_request_id")
        if not request_id or request_id in logged:
            raise ValueError("В access.log отсутствует или повторяется ID запроса")
        logged[request_id] = event
    if starts.keys() != logged.keys():
        raise ValueError("Набор клиентских запросов и записи Nginx не совпали")
    for request_id, start in starts.items():
        finish = finishes[request_id]
        event = logged[request_id]
        if start["traffic_class"] not in {"normal", "attack"}:
            raise ValueError("Неизвестный класс трафика")
        if finish["client_id"] != start["client_id"] or finish["traffic_class"] != start["traffic_class"]:
            raise ValueError("Начало и завершение запроса принадлежат разным клиентам")
        if finish["error"] is not None or finish["status"] not in (200, 404):
            raise ValueError("Клиент получил неожиданный HTTP-результат")
        if event["server_id"] != start["server_id"] or finish["server_id"] != start["server_id"]:
            raise ValueError("Запрос оказался в журнале другого сервера")
        if event["status"] != finish["status"]:
            raise ValueError("Статусы клиента и Nginx не совпали")
        if event["client_ip"] != client_ips[start["client_id"]]:
            raise ValueError("IP клиента в Nginx не совпал с адресом контейнера")
        if parse_report_time(finish["completed_at"], "completed_at") < parse_report_time(start["requested_at"], "requested_at"):
            raise ValueError("Завершение запроса оказалось раньше отправки")
    return sorted(starts.values(), key=lambda event: event["requested_at"])
