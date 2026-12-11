import argparse
import json
import os
import tempfile
from pathlib import Path

from floodwatch.core.recordings import load_run
from floodwatch.core.timeline import replay_frames
from floodwatch.core.features import FEATURE_SCHEMA, build_window_features


def feature_rows(run_dir, reader_max_age=5):
    run_dir, manifest = load_run(run_dir)
    for frame in replay_frames(run_dir, reader_max_age):
        yield from frame_features(frame, run_dir, manifest)


def frame_features(frame, run_dir, manifest):
    data = frame["report"]
    for server_id in frame["source_ids"]:
        observed_count, quality = frame["window_quality"][server_id]
        coverage = quality["log_coverage"]
        features = build_window_features(
            data["events"], server_id, frame["window_start"],
            frame["decision_at"], coverage,
        )
        yield {
            "feature_schema": FEATURE_SCHEMA,
            "run_id": manifest["run_id"],
            "origin": manifest.get("origin", "recorded_run"),
            "source_run": str(run_dir),
            "server_id": server_id,
            "decision_at": frame["decision_at"].isoformat(),
            "window_start": frame["window_start"].isoformat(),
            "window_end": frame["window_end"].isoformat(),
            "decision_delay_seconds": frame["decision_delay_seconds"],
            "observed_request_count": observed_count,
            "features": features,
            "data_quality": quality,
        }


def export_features(run_dir, output_path, reader_max_age=5):
    output_path = Path(output_path)
    if output_path.exists():
        raise FileExistsError(f"Файл уже существует, выбери новый путь: {output_path}")
    output_path.parent.mkdir(parents=True, exist_ok=True)
    temporary_path = None
    count = 0
    try:
        with tempfile.NamedTemporaryFile(
            mode="w", encoding="utf-8", prefix=f".{output_path.name}.",
            suffix=".tmp", dir=output_path.parent, delete=False,
        ) as file:
            temporary_path = Path(file.name)
            for row in feature_rows(run_dir, reader_max_age):
                file.write(json.dumps(row, ensure_ascii=False, allow_nan=False) + "\n")
                count += 1
        # Готовый файл появляется целиком. link откажет, если другой экспорт
        # успел создать его под тем же именем.
        os.link(temporary_path, output_path)
    finally:
        if temporary_path is not None:
            temporary_path.unlink()
    return count


def main():
    parser = argparse.ArgumentParser(description="Экспортировать признаки окон записанного прогона в JSONL")
    parser.add_argument("run_dir", type=Path)
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument("--reader-max-age", type=float, default=5)
    args = parser.parse_args()
    try:
        count = export_features(args.run_dir, args.output, args.reader_max_age)
    except (OSError, ValueError, KeyError, IndexError) as error:
        parser.exit(1, f"Не удалось экспортировать признаки: {error}\n")
    except KeyboardInterrupt:
        parser.exit(130, "Экспорт остановлен\n")
    print(f"Экспортировано строк {count}")
    print(f"Файл {args.output.resolve()}")


if __name__ == "__main__":
    main()
