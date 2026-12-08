"""Read-only inventory and deterministic preparation of labelled recordings."""

from bisect import bisect_left
from collections import Counter, defaultdict
from datetime import timedelta
import hashlib
import json
from pathlib import Path

from ..replay import feature_rows, load_run, run_catalog
from .inputs import InputHistory, WINDOW, horizon, utc


FUNCTIONAL = frozenset({
    "run-2026-11-21-coverage-001",
    "run-2026-11-21-scenario-002",
})
PARTITIONS = ("train", "validation", "test")
SCHEMA = "floodwatch_analytics_dataset_v2"
TARGET_SOURCE = "client_request_starts"
MISSING_EVIDENCE = [
    "Нужны независимые группы train, validation и test с обоими классами.",
    "Для проверки задержки нужны независимые тестовые эпизоды от 15 с.",
    "Для проверки ложных тревог нужны не менее 3 ч отдельного законного тестового фона, включая всплески.",
    "Для прогноза нужны полные последовательности из 12 окон и оба известных исхода дальнего интервала.",
]


def canonical(value) -> bytes:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, allow_nan=False, separators=(",", ":")).encode()


def digest(value) -> str:
    return hashlib.sha256(canonical(value)).hexdigest()


def file_digest(path: Path) -> str:
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def write_json(path: Path, value) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(path.suffix + ".tmp")
    temporary.write_bytes(json.dumps(value, ensure_ascii=False, sort_keys=True, allow_nan=False, indent=2).encode() + b"\n")
    temporary.replace(path)


def read_json(path: Path):
    return json.loads(path.read_text(encoding="utf-8"))


def jsonl(path: Path):
    if path.is_file():
        with path.open(encoding="utf-8") as lines:
            for line in lines:
                if line.strip():
                    yield json.loads(line)


def split_entries(path):
    if path is None:
        return {}
    document = read_json(path)
    if not isinstance(document, dict) or set(document) != {"runs"} or not isinstance(document["runs"], list):
        raise ValueError("Разбиение должно иметь форму {\"runs\": [...]}")
    entries, groups = {}, {}
    for entry in document["runs"]:
        if not isinstance(entry, dict) or set(entry) != {"run_id", "group", "split"}:
            raise ValueError("Запись разбиения должна иметь run_id, group и split")
        run_id, group, partition = (entry[key] for key in ("run_id", "group", "split"))
        if any(not isinstance(value, str) or not value.strip() for value in (run_id, group, partition)):
            raise ValueError("Пустое или неверное имя прогона, группы или части")
        if run_id in entries or run_id in FUNCTIONAL or partition not in PARTITIONS:
            raise ValueError(f"Повтор, функциональный прогон или неверная часть: {run_id}")
        if group in groups and groups[group] != partition:
            raise ValueError(f"Связанная группа {group} встречается в разных частях")
        groups[group] = partition
        entries[run_id] = entry
    return entries


def load_targets(run):
    labels = {}
    seen = set()
    for row in jsonl(run.path / "scenario_labels.jsonl"):
        start, end = utc(row["window_start"]), utc(row["window_end"])
        key = row["server_id"], start, end
        if row["run_id"] != run.run_id or key[0] not in run.source_ids or key in seen:
            raise ValueError("Повторная или чужая строка клиентской разметки")
        if end - start != WINDOW or start.second % 5 or start.microsecond:
            raise ValueError("Неверные границы метки")
        seen.add(key)
        if row.get("label_source") != TARGET_SOURCE or row.get("label_complete") is not True:
            continue
        if type(row.get("attack")) is not int or row["attack"] not in (0, 1):
            raise ValueError("Неверный класс полной метки")
        labels[key] = row["attack"]
    return labels


def load_client_starts(run, labels):
    path = run.path / "scenario_requests.jsonl"
    proof = run.path / "recording_validation.json"
    if not path.is_file() or not proof.is_file():
        return None, [], {}, ["Нет проверенного журнала времени отправки клиента"]
    validation = read_json(proof)
    if validation.get("all_request_ids_matched") is not True or validation.get("observations_match_access_logs") is not True:
        return None, [], {}, ["Проверка клиентского журнала и наблюдений не подтверждена"]

    starts = defaultdict(list)
    episodes = defaultdict(list)
    surges = defaultdict(list)
    counts, ids = Counter(), set()
    for event in jsonl(path):
        if event.get("kind") != "request_started":
            continue
        source, request = event["server_id"], event["request_id"]
        traffic, when = event["traffic_class"], utc(event["requested_at"])
        if (event["run_id"] != run.run_id or source not in run.source_ids or not request or request in ids
                or traffic not in {"normal", "attack"} or not run.started_at <= when < run.ended_at):
            raise ValueError("Несовместимая клиентская запись о начале запроса")
        ids.add(request)
        counts[source, traffic] += 1
        subtype = event.get("traffic_kind")
        if subtype is not None and (traffic != "normal" or subtype not in {"background", "legitimate_surge"}):
            raise ValueError("Неизвестный вид законного трафика в клиентском журнале")
        if subtype == "legitimate_surge":
            surges[source].append(when)
        if traffic == "attack":
            episode = event.get("episode_id")
            if not isinstance(episode, str) or not episode:
                raise ValueError("В положительной записи нет ID эпизода")
            starts[source].append(when)
            episodes[source, episode].append(when)

    if type(validation.get("requests")) is not int or validation["requests"] != len(ids):
        raise ValueError("Число начал запросов расходится с валидацией записи")
    for source, expected in validation.get("source_request_counts", {}).items():
        if sum(counts[source, kind] for kind in ("normal", "attack")) != expected:
            raise ValueError("Число клиентских записей источника расходится с валидацией")
    for traffic, expected in validation.get("traffic_class_counts", {}).items():
        if sum(counts[source, traffic] for source in run.source_ids) != expected:
            raise ValueError("Класс клиентских записей расходится с валидацией")

    starts = {source: sorted(starts[source]) for source in run.source_ids}
    for (source, begin, end), label in labels.items():
        if int(has_start(starts[source], begin, end)) != label:
            raise ValueError("Сырой клиентский журнал противоречит полной метке")
    return (
        {key: sorted(times) for key, times in sorted(episodes.items())},
        [{"run_id": run.run_id, "server_id": source, "episode_id": episode,
          "started_at": min(times).isoformat(), "last_sent_at": max(times).isoformat(),
          "requests": len(times)}
         for (source, episode), times in sorted(episodes.items())],
        {source: sorted(times) for source, times in surges.items()},
        [],
    )


def has_start(sorted_times, start, end):
    return bisect_left(sorted_times, start) < bisect_left(sorted_times, end)


def forecast_target(run, source, decision, labels, starts):
    if starts is None:
        return None
    begin, end = horizon(decision)
    if begin < run.started_at or end > run.ended_at:
        return None
    slot = begin.replace(second=begin.second // 5 * 5, microsecond=0)
    while slot < end:
        if (source, slot, slot + WINDOW) not in labels:
            return None
        slot += WINDOW
    return int(has_start(starts[source], begin, end))


def continuation_target(run, source, decision, labels, episodes):
    """Continuation belongs to the episode already active at decision time."""
    if episodes is None:
        return None
    active = [times for (server, _), times in episodes.items()
              if server == source and times[0] <= decision <= times[-1]]
    if len(active) != 1:
        return None
    return forecast_target(run, source, decision, labels, {source: active[0]})


def input_hashes(run):
    raw = {}
    _, manifest = load_run(run.path)
    # Include every stream that the existing replay might use but no private raw
    # entries in the report itself.
    for source in manifest["sources"]:
        directory = run.path / source["directory"]
        for path in sorted(directory.iterdir()):
            if path.is_file() and path.suffix in {".jsonl", ".json", ".log", ".conf"}:
                raw[f"{source['server_id']}/{path.name}"] = file_digest(path)
    fingerprints = [value for name, value in raw.items() if name.endswith("/access_observed.jsonl")]
    relevant = {name: file_digest(run.path / name) for name in (
        "run.json", "scenario_labels.jsonl", "scenario_requests.jsonl", "recording_validation.json",
    ) if (run.path / name).is_file()}
    return digest({"streams": raw, "files": relevant}), digest(sorted(fingerprints))


def inspect_run(run):
    labels = load_targets(run)
    episode_starts, episodes, surges, issues = load_client_starts(run, labels)
    history = InputHistory()
    windows, coverage = [], Counter()
    seen = set()
    for row in feature_rows(run.path):
        source = row["server_id"]
        begin, end, decision = (utc(row[key]) for key in ("window_start", "window_end", "decision_at"))
        x_detector, x_forecast = history.append(row)
        key = source, begin, end
        label = labels.get(key) if run.started_at <= begin and end <= run.ended_at else None
        traffic = None
        if episode_starts is not None and label is not None:
            if label == 1:
                traffic = "http_flood"
            else:
                traffic = "legitimate_surge" if has_start(surges.get(source, ()), begin, end) else "background"
        seen.add(key)
        state = row["data_quality"]["log_coverage"]
        coverage[state] += 1
        windows.append({
            "run_id": run.run_id, "server_id": source,
            "window_start": begin.isoformat(), "window_end": end.isoformat(), "decision_at": decision.isoformat(),
            "coverage": state, "detector_x": x_detector, "forecast_x": x_forecast,
            "detector_y": label, "traffic": traffic,
            "forecast_y": continuation_target(run, source, decision, labels, episode_starts),
        })
    unused = len(set(labels) - seen)
    if unused:
        issues.append(f"{unused} меток без совпадающего окна replay")
    comparable = [row for row in windows if row["detector_x"] is not None and row["detector_y"] is not None]
    inputs, observation_copy = input_hashes(run)
    return {
        "run_id": run.run_id, "origin": run.origin, "replay": True,
        "windows": len(windows), "coverage": dict(coverage), "client_labels": len(labels),
        "detector_comparable": len(comparable), "positive_comparable": sum(row["detector_y"] for row in comparable),
        "longest_complete_history_capped_at_12": history.max_history,
        "forecast_comparable": sum(row["forecast_x"] is not None and row["forecast_y"] is not None for row in windows),
        "positive_episodes": len(episodes), "client_log_verified": episode_starts is not None,
        "legitimate_surge_comparable": sum(row["traffic"] == "legitimate_surge" for row in comparable),
        "input_sha256": inputs, "observation_copy_sha256": observation_copy, "notes": issues,
    }, windows, episodes


def excluded_reason(path: Path):
    if not (path / "run.json").is_file():
        return "Нет манифеста run.json"
    try:
        _, manifest = load_run(path)
    except (OSError, ValueError, TypeError, KeyError, AttributeError, RuntimeError):
        return "Старый или неполный манифест"
    if manifest.get("state") != "complete":
        return "Прогон не завершён"
    if not any((path / source["directory"] / "access_observed.jsonl").is_file() for source in manifest["sources"]):
        return "Нет access_observed.jsonl"
    return "Манифест не проходит проверку replay"


def prepare(root: Path, split: Path | None, *, synthetic=False):
    catalog = run_catalog(root)
    entries = split_entries(split)
    unknown = entries.keys() - catalog.keys()
    if unknown:
        raise ValueError(f"Разбиение ссылается на отсутствующие прогоны: {', '.join(sorted(unknown))}")
    inventory, selected, episodes, copies = [], [], [], {}
    for path in sorted(root.iterdir()):
        if path.is_symlink() or not path.is_dir():
            continue
        if path.name not in catalog:
            inventory.append({"run_id": path.name, "replay": False, "reason": excluded_reason(path)})
            continue
        run = catalog[path.name]
        try:
            item, windows, evidence = inspect_run(run)
        except (OSError, ValueError, TypeError, KeyError, AttributeError) as error:
            if path.name in entries:
                raise ValueError(f"{path.name}: {error}") from error
            inventory.append({"run_id": path.name, "replay": True, "reason": str(error)})
            continue
        entry = entries.get(run.run_id)
        if run.run_id in FUNCTIONAL:
            item["reason"] = "Функциональная проверка"
        elif run.origin == "synthetic_test" and not synthetic:
            item["reason"] = "Синтетическая запись только для тестов"
        elif synthetic and run.origin != "synthetic_test":
            item["reason"] = "Реальная запись исключена из синтетического теста"
        elif not item["client_log_verified"] or not item["detector_comparable"]:
            item["reason"] = "Нет пригодных полных окон с проверенными метками"
        elif not entry:
            item["reason"] = "Нет назначения в независимом разбиении"
        else:
            fingerprint = item["observation_copy_sha256"]
            if fingerprint in copies:
                raise ValueError(f"Точные копии наблюдений: {copies[fingerprint]} и {run.run_id}")
            copies[fingerprint] = run.run_id
            item.update(entry)
            selected.extend({**row, "split": entry["split"]} for row in windows)
            episodes.extend({**episode, "split": entry["split"]} for episode in evidence)
        if entry and "split" not in item:
            raise ValueError(f"{run.run_id}: {item['reason']}")
        inventory.append(item)

    groups = {
        partition: sorted({entry["group"] for entry in entries.values() if entry["split"] == partition})
        for partition in PARTITIONS
    }
    return {
        "schema": SCHEMA, "provenance": "synthetic_test" if synthetic else "recorded",
        "runs_found": len(inventory), "replay_runs": len(catalog), "allocated_groups": groups,
        "split_sha256": digest(entries), "inventory": inventory, "rows": selected, "episodes": episodes,
        "status": "prepared" if selected else "blocked",
        "missing_evidence": MISSING_EVIDENCE if not selected else [],
        "stub_status": {
            "status": "not_evaluated", "usable_comparison_groups": 0,
            "reason": "Нет сопоставимых независимых групп с двумя свежими снимками одного поколения источника.",
        },
    }
