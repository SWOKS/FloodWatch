"""Command line for FloodWatch's separate offline synthetic experiment."""

import argparse
import json
from pathlib import Path

from .data import read_json, write_json
from .offline_data import inventory, prepare
from .offline_experiment import evaluate, train
from .offline_fixture import DEFAULT_SEED, simulate


def main():
    parser = argparse.ArgumentParser(description="Синтетический офлайн-эксперимент FloodWatch")
    commands = parser.add_subparsers(dest="command", required=True)
    command = commands.add_parser("simulate", help="Записать HTTP-фикстуры, клиентские метки и разбиение")
    command.add_argument("--output", type=Path, required=True)
    command.add_argument("--seed", type=int, default=DEFAULT_SEED)
    for name in ("inventory", "prepare"):
        command = commands.add_parser(name)
        command.add_argument("--fixture", type=Path, required=True)
        if name == "prepare":
            command.add_argument("--output", type=Path, required=True)
    for name in ("train", "evaluate"):
        command = commands.add_parser(name)
        command.add_argument("--dataset", type=Path, required=True)
        command.add_argument("--artifact", type=Path, required=True)
        if name == "evaluate":
            command.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    try:
        if args.command == "simulate":
            result = simulate(args.output, args.seed)
        elif args.command in {"inventory", "prepare"}:
            dataset = prepare(args.fixture)
            if args.command == "prepare":
                write_json(args.output, dataset)
            result = inventory(dataset)
        elif args.command == "train":
            result = train(read_json(args.dataset), args.artifact)
        else:
            result = evaluate(read_json(args.dataset), args.artifact)
            write_json(args.output, result)
    except (OSError, ValueError, TypeError, KeyError) as error:
        parser.exit(2, f"Ошибка офлайн-эксперимента: {error}\n")
    print(json.dumps(result, ensure_ascii=False, allow_nan=False, sort_keys=True, indent=2))


if __name__ == "__main__":
    main()
