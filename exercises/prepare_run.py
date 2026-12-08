import argparse
import json
import re
from datetime import datetime, timezone
from pathlib import Path
from shutil import copyfile


PROJECT_DIR = Path(__file__).resolve().parent.parent
LAB_DIR = PROJECT_DIR / "data" / "lab"
SOURCES = [
    {
        "server_id": "lab-nginx-pilot",
        "status_url": "http://127.0.0.1:8092/_status",
        "directory": "lab-nginx-pilot",
    },
    {
        "server_id": "lab-nginx-2",
        "status_url": "http://127.0.0.1:8081/_status",
        "directory": "lab-nginx-2",
    },
]


def utc_now():
    return datetime.now(timezone.utc).isoformat()


def write_run(run_dir, manifest):
    temporary_path = run_dir / "run.json.tmp"
    with temporary_path.open("w", encoding="utf-8") as file:
        file.write(json.dumps(manifest, ensure_ascii=False, indent=2) + "\n")
    temporary_path.replace(run_dir / "run.json")


def load_run(run_dir):
    run_dir = Path(run_dir).resolve()
    with (run_dir / "run.json").open(encoding="utf-8") as file:
        manifest = json.load(file)
    sources = manifest["sources"]
    if not sources or len({source["server_id"] for source in sources}) != len(sources):
        raise ValueError("В run.json нужны источники с разными server_id")
    directories = []
    for source in sources:
        directory = (run_dir / source["directory"]).resolve()
        if directory == run_dir or not directory.is_relative_to(run_dir):
            raise ValueError("Папка источника должна находиться внутри прогона")
        directories.append(directory)
    if len(set(directories)) != len(directories):
        raise ValueError("Для каждого источника нужна отдельная папка")
    return run_dir, manifest


def prepare_run(run_id, purpose="Проверка сбора двух источников"):
    if re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]*", run_id) is None:
        raise ValueError("В run_id допустимы латинские буквы, цифры, дефис и подчёркивание")
    run_dir = LAB_DIR / run_id
    # mkdir без exist_ok защищает уже существующий опыт.
    run_dir.mkdir(parents=True)
    config_names = ("slow-pilot.conf", "server-2.conf")
    for source, config_name in zip(SOURCES, config_names):
        directory = run_dir / source["directory"]
        directory.mkdir()
        copyfile(PROJECT_DIR / "lab" / "nginx" / config_name, directory / "nginx.conf")
    manifest = {
        "run_id": run_id,
        "purpose": purpose,
        "created_at": utc_now(),
        "started_at": None,
        "ended_at": None,
        "state": "prepared",
        "sources": SOURCES,
    }
    write_run(run_dir, manifest)
    return run_dir


def main():
    parser = argparse.ArgumentParser(description="Создать отдельную папку опыта FloodWatch")
    parser.add_argument("run_id")
    parser.add_argument("--purpose", default="Проверка сбора двух источников")
    args = parser.parse_args()
    try:
        run_dir = prepare_run(args.run_id, args.purpose)
    except (OSError, ValueError) as error:
        parser.exit(1, f"Не удалось подготовить прогон: {error}\n")
    print(run_dir)


if __name__ == "__main__":
    main()
