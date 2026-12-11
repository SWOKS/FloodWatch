import argparse
import json
from pathlib import Path
from time import sleep
from urllib.request import Request, urlopen
from http.client import HTTPException
from uuid import uuid4
from contextlib import ExitStack
from floodwatch.core.access_log import collect_access_once, save_reader_status

from floodwatch.core.recordings import LAB_DIR, load_run, utc_now, write_run
from floodwatch.core.coverage import valid_profile

def save_status_snapshot(server_id, status_url, output_path):
    attempted_at = utc_now()
    error = None
    try:
        with urlopen(status_url, timeout=2) as response:
            raw_status = response.read().decode("utf-8")
    except (OSError, HTTPException) as err:
        error = str(err)
        ok = False
        raw_status = None
    else:
        ok = True
    snapshot = {
        "server_id": server_id,
        "attempted_at": attempted_at,
        "observed_at": utc_now(),
        "raw_status": raw_status,
        "ok": ok,
        "error": error
    }
    with open(output_path, "a", encoding="utf-8") as file:
        file.write(json.dumps(snapshot) + "\n")

def collect_snapshots(sources, samples, interval):
    for sample_number in range(samples):
        for server_id, status_url, output_path in sources:
            save_status_snapshot(server_id, status_url, output_path)
        if sample_number + 1 < samples:
            sleep(interval)

def save_log_probe(server_id, url, output_path):
    probe = {"server_id": server_id, "probe_id": uuid4().hex, "attempted_at": utc_now()}
    try:
        request = Request(url, headers={"X-FloodWatch-Probe-Id": probe["probe_id"]})
        with urlopen(request, timeout=0.5) as response:
            probe["ok"] = response.status == 204
            probe["error"] = None if probe["ok"] else f"HTTP {response.status}"
    except (OSError, HTTPException) as exc:
        probe.update(ok=False, error=str(exc))
    probe["observed_at"] = utc_now()
    with output_path.open("a", encoding="utf-8") as file:
        file.write(json.dumps(probe) + "\n")


def collect_run_data(sources, samples, interval, profiles=None):
    profiles = profiles or {}
    readers = {}
    producers = {}
    with ExitStack() as stack:
        for server_id, _, status_path in sources:
            directory = status_path.parent
            reader_status_path = directory / "access_reader_status.jsonl"

            try:
                input_file = stack.enter_context((directory / "access.jsonl").open("r", encoding="utf-8"))
            except OSError as exc:
                save_reader_status(server_id, reader_status_path, False, 0, error=str(exc))
                continue

            output_file = stack.enter_context((directory / "access_observed.jsonl").open("a", encoding="utf-8"))
            readers[server_id] = (input_file, output_file, reader_status_path)

            if server_id in profiles:
                producer_path = directory / "producer_reader_status.jsonl"
                try:
                    error_file = stack.enter_context((directory / "error.log").open("r", encoding="utf-8"))
                except OSError as exc:
                    save_reader_status(server_id, producer_path, False, 0, error=str(exc))
                else:
                    error_output = stack.enter_context((directory / "producer_errors_observed.jsonl").open("a", encoding="utf-8"))
                    producers[server_id] = (error_file, error_output, producer_path)

        for sample_number in range(samples):
            for server_id, status_url, status_path in sources:
                save_status_snapshot(server_id, status_url, status_path)
                if server_id in profiles:
                    save_log_probe(server_id, profiles[server_id]["probe_url"], status_path.parent / "log_probes.jsonl")
                if server_id in readers:
                    input_file, output_file, reader_status_path = readers[server_id]
                    if not collect_access_once(server_id, input_file, output_file, reader_status_path, audit=server_id in profiles):
                        readers.pop(server_id)
                if server_id in producers:
                    if not collect_access_once(server_id, *producers[server_id], audit=True):
                        producers.pop(server_id)

            if sample_number + 1 < samples:
                sleep(interval)

def collect_run(run_dir, samples=25, interval=1):
    run_dir, manifest = load_run(run_dir)
    # Только один сборщик может владеть прогоном одновременно.
    lock_path = run_dir / ".collecting"
    with lock_path.open("x", encoding="utf-8"):
        pass
    try:
        run_dir, manifest = load_run(run_dir)
        sources = [
            (
                source["server_id"],
                source["status_url"],
                run_dir / source["directory"] / "status.jsonl",
            )
            for source in manifest["sources"]
        ]
        if manifest["started_at"] is not None or any(path.exists() for _, _, path in sources):
            raise ValueError("Этот прогон уже использовался. Подготовь новый run_id")
        manifest["started_at"] = utc_now()
        manifest["state"] = "collecting"
        manifest["samples_per_source"] = samples
        manifest["interval_seconds"] = interval
        profiles = {
            source["server_id"]: profile for source in manifest["sources"]
            if (profile := valid_profile(source, run_dir / source["directory"])) is not None
        }
        write_run(run_dir, manifest)
        try:
            collect_run_data(sources, samples, interval, profiles)
        except KeyboardInterrupt:
            manifest["state"] = "interrupted"
            raise
        except Exception:
            manifest["state"] = "failed"
            raise
        else:
            manifest["state"] = "complete"
        finally:
            manifest["ended_at"] = utc_now()
            write_run(run_dir, manifest)
    finally:
        lock_path.unlink()


def main():
    parser = argparse.ArgumentParser(description="Сохранить снимки Nginx в выбранный прогон")
    parser.add_argument("run_dir", nargs="?", type=Path)
    parser.add_argument("--samples", type=int, default=25)
    parser.add_argument("--interval", type=float, default=1)
    args = parser.parse_args()
    if args.samples < 1 or not 0 <= args.interval < float("inf"):
        parser.error("Нужно samples >= 1 и конечное interval >= 0")
    try:
        if args.run_dir is not None:
            collect_run(args.run_dir, args.samples, args.interval)
        else:
            # Старый запуск без аргументов сохраняет привычные пути.
            sources = [
                ("lab-nginx-pilot", "http://127.0.0.1:8092/_status", LAB_DIR / "slow-pilot-001/status.jsonl"),
                ("lab-nginx-2", "http://127.0.0.1:8081/_status", LAB_DIR / "two-sources-001/server-2/status.jsonl"),
            ]
            collect_snapshots(sources, args.samples, args.interval)
    except (OSError, ValueError, KeyError) as error:
        parser.exit(1, f"Сбор остановлен: {error}\n")
    except KeyboardInterrupt:
        parser.exit(130, "Сбор прерван\n")


if __name__ == "__main__":
    main()
