"""Prepare the synthetic-only offline split using the shared causal replay."""

from collections import Counter, defaultdict
from datetime import timedelta

from ..replay import run_catalog
from .data import PARTITIONS, digest, has_start, load_client_starts, load_targets, prepare as prepare_runs
from .data import read_json, split_entries
from .experiment import REQUEST_COUNT, UNIQUE_IPS
from .inputs import WINDOW, horizon, utc
from .offline_fixture import SCHEMA as FIXTURE_SCHEMA, fixture_manifest


SCHEMA = "floodwatch_offline_dataset_v1"
ONSET_HORIZON = timedelta(seconds=30)
TRAFFIC_CLASSES = ("background", "legitimate_surge", "http_flood")


def read_allocation(root):
    manifest = read_json(root / "manifest.json")
    if (manifest.get("schema") != FIXTURE_SCHEMA or type(manifest.get("seed")) is not int
            or manifest != fixture_manifest(manifest["seed"])):
        raise ValueError("Разметка групп и семейств отличается от зафиксированного манифеста")
    expected = {entry["run_id"]: entry for entry in manifest["runs"]}
    allocation = split_entries(root / "split.json")
    if allocation != {run_id: {k: entry[k] for k in ("run_id", "group", "split")}
                      for run_id, entry in expected.items()}:
        raise ValueError("Файл split.json не соответствует зафиксированному назначению")
    runs_path = root / "runs"
    catalog = run_catalog(runs_path)
    if set(catalog) != set(expected) or {path.name for path in runs_path.iterdir()} != set(expected):
        raise ValueError("В каталоге прогонов есть лишние или отсутствуют объявленные прогоны")
    for run_id, run in catalog.items():
        local = read_json(run.path / "run.json")
        if run.origin != "synthetic_test" or local.get("scenario_family") != expected[run_id]["family"]:
            raise ValueError(f"{run_id}: несовместимое происхождение или семейство")
    return manifest, expected, catalog


def observed_interval(labels, source, start, end):
    """Client completeness is required in every slot intersecting [start, end)."""
    slot = start.replace(second=start.second // 5 * 5, microsecond=0)
    while slot < end:
        if (source, slot, slot + WINDOW) not in labels:
            return False
        slot += WINDOW
    return True


def targets(labels, episodes, source, decision):
    """Return labels and reasons for two distinct strictly prospective tasks."""
    active = [starts for starts in episodes.values() if starts[0] <= decision <= starts[-1]]
    future_begin, future_end = horizon(decision)
    if not active:
        continuation, continuation_reason = None, "no_active_episode_at_decision"
    elif len(active) > 1:
        continuation, continuation_reason = None, "multiple_active_episodes_at_decision"
    elif not observed_interval(labels, source, future_begin, future_end):
        continuation, continuation_reason = None, "continuation_horizon_incomplete"
    else:
        continuation, continuation_reason = int(has_start(active[0], future_begin, future_end)), None

    onset_end = decision + ONSET_HORIZON
    future = sorted((starts[0], episode) for episode, starts in episodes.items()
                    if decision < starts[0] < onset_end)
    if active:
        onset, onset_reason, next_episode = None, "episode_already_active_at_decision", None
    elif future:
        onset, onset_reason, next_episode = 1, None, future[0][1]
    elif not observed_interval(labels, source, decision, onset_end):
        onset, onset_reason, next_episode = None, "onset_horizon_incomplete", None
    else:
        onset, onset_reason, next_episode = 0, None, None
    return continuation, continuation_reason, onset, onset_reason, next_episode


def annotate_run(rows, labels, episode_starts):
    episodes = defaultdict(dict)
    for (server, episode), starts in episode_starts.items():
        episodes[server][episode] = starts
    for row in rows:
        source, decision = row["server_id"], utc(row["decision_at"])
        continued, continued_reason, onset, onset_reason, next_episode = targets(
            labels, episodes[source], source, decision,
        )
        if row["forecast_y"] != continued:
            raise ValueError("Цель продолжения расходится с общим протоколом v1.1")
        row["onset_y"] = onset
        row["onset_episode_id"] = next_episode
        detector_reasons = []
        if row["detector_x"] is None:
            detector_reasons.append("server_window_not_complete")
        if row["detector_y"] is None:
            detector_reasons.append("current_client_label_incomplete")
        history_reason = ["history_has_fewer_than_12_consecutive_complete_windows"] if row["forecast_x"] is None else []
        row["exclusions"] = {
            "detector": detector_reasons,
            "continuation": history_reason + ([continued_reason] if continued_reason else []),
            "onset": history_reason + ([onset_reason] if onset_reason else []),
        }


def prepare(root):
    manifest, assignments, catalog = read_allocation(root)
    dataset = prepare_runs(root / "runs", root / "split.json", synthetic=True)
    by_run = defaultdict(list)
    for row in dataset["rows"]:
        assignment = assignments[row["run_id"]]
        row.update(group=assignment["group"], family=assignment["family"])
        by_run[row["run_id"]].append(row)
    for item in dataset["inventory"]:
        item["family"] = assignments[item["run_id"]]["family"]
    for run_id, rows in by_run.items():
        run = catalog[run_id]
        labels = load_targets(run)
        episode_starts, _, _, _ = load_client_starts(run, labels)
        annotate_run(rows, labels, episode_starts)
    dataset.update(schema=SCHEMA, manifest=manifest, manifest_sha256=digest(manifest))
    validate_dataset(dataset)
    return dataset


def validate_dataset(dataset):
    if dataset.get("schema") != SCHEMA or dataset.get("provenance") != "synthetic_test":
        raise ValueError("Этот эксперимент принимает только подготовленный офлайн-синтетический набор")
    manifest = dataset["manifest"]
    if (type(manifest.get("seed")) is not int or manifest != fixture_manifest(manifest["seed"])
            or dataset["manifest_sha256"] != digest(manifest)):
        raise ValueError("Изменён зафиксированный манифест")
    expected = {entry["run_id"]: entry for entry in manifest["runs"]}
    allocated = {part: sorted(entry["group"] for entry in expected.values() if entry["split"] == part)
                 for part in PARTITIONS}
    legacy_entries = {run_id: {k: entry[k] for k in ("run_id", "group", "split")}
                      for run_id, entry in expected.items()}
    if dataset["allocated_groups"] != allocated or dataset["split_sha256"] != digest(legacy_entries):
        raise ValueError("Нарушена целостность разбиения подготовленного набора")

    def assignments_match(items, fields):
        return all(item["run_id"] in expected
                   and all(item[field] == expected[item["run_id"]][field] for field in fields)
                   for item in items)

    inventory = dataset["inventory"]
    if ({item["run_id"] for item in inventory} != set(expected) or len(inventory) != len(expected)
            or not assignments_match(inventory, ("group", "split", "family"))):
        raise ValueError("Инвентаризация расходится с манифестом")
    rows = dataset["rows"]
    keys = {(row["run_id"], row["server_id"], row["window_start"]) for row in rows}
    if (len(keys) != len(rows) or {row["run_id"] for row in rows} != set(expected)
            or not assignments_match(rows, ("group", "split", "family"))
            or not assignments_match(dataset["episodes"], ("split",))):
        raise ValueError("Повторные или неверно распределённые окна/эпизоды")


def class_overlap(rows):
    counts = {name: Counter() for name in TRAFFIC_CLASSES}
    for row in rows:
        x = row["detector_x"]
        if x is not None and row["traffic"] in counts:
            counts[row["traffic"]][(x[REQUEST_COUNT], x[UNIQUE_IPS])] += 1
    common = set.intersection(*(set(group) for group in counts.values()))
    pair_sizes = {
        f"{left}:{right}": len(set(counts[left]) & set(counts[right]))
        for li, left in enumerate(TRAFFIC_CLASSES)
        for right in TRAFFIC_CLASSES[li + 1:]
    }
    return {
        "windows_by_traffic": {name: sum(values.values()) for name, values in counts.items()},
        "joint_pairs_shared_by_two": pair_sizes,
        "joint_pairs_shared_by_all_three": len(common),
        "examples": [{"request_count": pair[0], "unique_ips": pair[1],
                      "windows_by_traffic": {kind: counts[kind][pair] for kind in TRAFFIC_CLASSES}}
                     for pair in sorted(common)[:8]],
    }


def inventory(dataset):
    result = {}
    tasks = {"detector": "detector_y", "continuation": "forecast_y", "onset": "onset_y"}
    for split in PARTITIONS:
        selected = [row for row in dataset["rows"] if row["split"] == split]
        assignments = [item for item in dataset["manifest"]["runs"] if item["split"] == split]
        summary = {}
        for task, label in tasks.items():
            counts = Counter(row[label] for row in selected if not row["exclusions"][task])
            reasons = Counter(reason for row in selected for reason in row["exclusions"][task])
            summary[task] = {
                "eligible": sum(counts.values()), "negative": counts[0], "positive": counts[1],
                "excluded": len(selected) - sum(counts.values()), "exclusion_reasons": dict(reasons),
            }
        result[split] = {
            "groups": len({item["group"] for item in assignments}),
            "runs": assignments, "families": dict(Counter(item["family"] for item in assignments)),
            "windows": len(selected), "source_hours": len(selected) * WINDOW.total_seconds() / 3600,
            "positive_episodes": sum(episode["split"] == split for episode in dataset["episodes"]),
            "coverage": dict(Counter(row["coverage"] for row in selected)),
            "traffic_overlap": class_overlap(selected), "tasks": summary,
        }
    return {
        "status": "prepared", "provenance": "synthetic_test", "seed": dataset["manifest"]["seed"],
        "split_sha256": dataset["split_sha256"], "manifest_sha256": dataset["manifest_sha256"],
        "holdout_families": dataset["manifest"]["holdout_families"], "partitions": result,
        "traffic_overlap": class_overlap(dataset["rows"]),
        "notes": [
            "У окна может быть несколько причин исключения.",
            "Условие тревоги или спокойствия фиксированного детектора применяется после обучения.",
        ],
    }
