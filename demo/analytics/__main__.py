"""The inventory, preparation, fitting and frozen reporting commands."""

import argparse
import json
from pathlib import Path

from ..replay import DEFAULT_RUNS_DIR, DEFAULT_THRESHOLD
from .data import prepare, read_json, write_json
from .experiment import evaluate, split_summary, train
from .report import compose_report, frozen_report
from .simulate import DEFAULT_SEED, simulate


def main():
    parser = argparse.ArgumentParser(description="Аналитический модуль FloodWatch v1.1")
    commands = parser.add_subparsers(dest="command", required=True)
    for name in ("inventory", "prepare"):
        command = commands.add_parser(name)
        command.add_argument("--runs-dir", type=Path, default=DEFAULT_RUNS_DIR)
        command.add_argument("--split", type=Path)
        command.add_argument("--synthetic", action="store_true", help="Отдельный прогон по офлайн-фикстурам")
        if name == "prepare":
            command.add_argument("--output", type=Path, required=True)
    for name in ("train", "evaluate"):
        command = commands.add_parser(name)
        command.add_argument("--dataset", type=Path, required=True)
        command.add_argument("--artifact", type=Path, required=True)
        if name == "train":
            command.add_argument("--baseline-threshold", default=DEFAULT_THRESHOLD)
        else:
            command.add_argument("--output", type=Path)
            command.add_argument("--baseline-threshold", help="Порог для отдельной оценки фона без модели")
    command = commands.add_parser("simulate", help="Создать офлайн HTTP-фикстуры и разбиение")
    command.add_argument("--output", type=Path, required=True)
    command.add_argument("--seed", type=int, default=DEFAULT_SEED)
    command = commands.add_parser("report", help="Зафиксировать раздельные отчёты для панели")
    command.add_argument("--real", type=Path)
    command.add_argument("--synthetic", type=Path)
    command.add_argument("--output", type=Path, required=True)
    command = commands.add_parser("compose-report", help="Собрать отчёт v1.2 для панели")
    for name in ("legacy", "offline", "inventory", "recordings", "output"):
        command.add_argument(f"--{name}", type=Path, required=True)
    args = parser.parse_args()
    try:
        if args.command in {"inventory", "prepare"}:
            dataset = prepare(args.runs_dir, args.split, synthetic=args.synthetic)
            if args.command == "prepare":
                write_json(args.output, dataset)
            result = {key: value for key, value in dataset.items() if key not in {"rows", "episodes"}}
            result["splits"] = split_summary(dataset)
        elif args.command == "train":
            result = train(read_json(args.dataset), args.artifact, args.baseline_threshold)
        elif args.command == "evaluate":
            result = evaluate(read_json(args.dataset), args.artifact, args.baseline_threshold)
            if args.output is not None:
                write_json(args.output, result)
        elif args.command == "simulate":
            result = simulate(args.output, args.seed)
        elif args.command == "report":
            report = frozen_report(args.real, args.synthetic)
            write_json(args.output, report)
            result = {"status": "published", "version": report["version"], "output": str(args.output)}
        else:
            report = compose_report(args.legacy, args.offline, args.inventory, args.recordings)
            write_json(args.output, report)
            result = {"status": "published", "version": report["version"], "output": str(args.output)}
    except (OSError, ValueError, TypeError, KeyError) as error:
        parser.exit(2, f"Ошибка аналитического контура: {error}\n")
    print(json.dumps(result, ensure_ascii=False, allow_nan=False, sort_keys=True, indent=2))


if __name__ == "__main__":
    main()
