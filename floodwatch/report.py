"""Compare issued baseline decisions with separate client labels after replay."""

import argparse
from collections import Counter
import json
import os
from pathlib import Path

from .replay import (
    DEFAULT_RUNS_DIR,
    DEFAULT_THRESHOLD,
    RULE_VERSION,
    parse_report_time,
    positive_threshold,
    replay_steps,
    run_catalog,
)


LABEL_SOURCE = "client_request_starts"


def key_for(row):
    return (
        row["run_id"],
        row["server_id"],
        parse_report_time(row["window_start"], "window_start"),
        parse_report_time(row["window_end"], "window_end"),
    )


def load_labels(path):
    if not path.is_file():
        return {}
    labels = {}
    seen = set()
    with path.open(encoding="utf-8") as file:
        for line in file:
            if not line.strip():
                continue
            row = json.loads(line)
            key = key_for(row)
            if key in seen:
                raise ValueError("Повтор ключа окна в клиентских метках")
            seen.add(key)
            if (
                row.get("label_source") == LABEL_SOURCE
                and row.get("label_complete") is True
                and type(row.get("attack")) is int
                and row["attack"] in (0, 1)
            ):
                labels[key] = row["attack"]
    return labels


def run_report(run, threshold):
    steps = replay_steps(run.path, threshold)
    labels = load_labels(run.path / "scenario_labels.jsonl")
    comparison = Counter()
    total = valid_labels = unavailable = 0
    for step in steps:
        for source in step["sources"]:
            total += 1
            key = key_for({**step, "run_id": run.run_id, "server_id": source["server_id"]})
            label = labels.get(key)
            decision = source["decision"]
            valid_labels += label is not None
            unavailable += decision == "unavailable"
            if label is not None and decision != "unavailable":
                comparison[decision, label] += 1

    return {
        "run_id": run.run_id,
        "rule_version": RULE_VERSION,
        "threshold": threshold,
        "scope": "Функциональная сверка одного записанного прогона",
        "label_source": LABEL_SOURCE,
        "windows": {
            "total": total,
            "valid_client_label": valid_labels,
            "missing_or_unusable_client_label": total - valid_labels,
            "decision_unavailable": unavailable,
            "compared": sum(comparison.values()),
        },
        "comparison": {
            "alert_when_label_positive": comparison["alert", 1],
            "alert_when_label_negative": comparison["alert", 0],
            "normal_when_label_positive": comparison["normal", 1],
            "normal_when_label_negative": comparison["normal", 0],
        },
    }


def main():
    parser = argparse.ArgumentParser(description="Сверить базовый метод с клиентскими метками записанного прогона")
    parser.add_argument("run_id")
    parser.add_argument("--threshold", default=os.environ.get("FLOODWATCH_THRESHOLD", DEFAULT_THRESHOLD))
    args = parser.parse_args()
    run_dir = Path(os.environ.get("FLOODWATCH_RUNS_DIR", DEFAULT_RUNS_DIR))
    try:
        threshold = positive_threshold(args.threshold)
        run = run_catalog(run_dir).get(args.run_id)
        if run is None:
            raise ValueError("Записанный прогон не найден")
        result = run_report(run, threshold)
    except (OSError, ValueError, TypeError, KeyError) as error:
        parser.exit(1, f"Не удалось сформировать отчёт: {error}\n")
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
