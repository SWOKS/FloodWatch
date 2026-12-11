"""Read local Nginx journals and close causal windows independently of API clients."""

from collections import deque
from datetime import datetime, timedelta, timezone
import json
import logging
import os
import socket
from threading import Event, Lock, Thread
from urllib.error import URLError
from urllib.request import build_opener, ProxyHandler, Request
from uuid import uuid4

from . import store
from .nginx import CONFIG, LOGS, PORT, SOURCE, URL
from .replay import RULE_VERSION, window_step
from floodwatch.core.feature_export import frame_features
from floodwatch.core.coverage import DECISION_DELAY_SECONDS, PROFILE, PROBE_PATH, config_digest, nginx_config
from floodwatch.core.recordings import write_run
from floodwatch.core.access_log import collect_access_once, save_reader_status
from floodwatch.core.windows import WINDOW_SIZE, window_start
from floodwatch.core.timeline import LIVE_EVIDENCE_AGE, LIVE_RECORDING_PROFILE, decision_frame


LOGGER = logging.getLogger(__name__)
# Never send observation probes through a system proxy.
OPENER = build_opener(ProxyHandler({}))
POLL_SECONDS = 0.6
HISTORY_WINDOWS = 60
JOURNALS = {
    "access_lines": "access_observed.jsonl",
    "reader_lines": "access_reader_status.jsonl",
    "probe_lines": "log_probes.jsonl",
    "producer_status_lines": "producer_reader_status.jsonl",
}


class NotReady(RuntimeError):
    pass


def now():
    return datetime.now(timezone.utc)


def nginx_ready():
    try:
        with socket.create_connection(("127.0.0.1", PORT), timeout=0.15):
            pass
        return (
            (LOGS / "access.jsonl").is_file() and (LOGS / "error.log").is_file()
            and CONFIG.read_text(encoding="utf-8") == nginx_config(SOURCE)
        )
    except OSError:
        return False


class LogReader:
    """Track one open descriptor, invalidating a replaced or truncated journal."""

    def __init__(self, path, output, status):
        self.path = path
        self.output = output
        self.status = status
        self.stream = None
        self.skip_history = True

    def close(self):
        if self.stream is not None:
            self.stream.close()
            self.stream = None

    def read(self):
        try:
            current = self.path.stat()
            if self.stream is not None:
                open_stat = os.fstat(self.stream.fileno())
                if (
                    (current.st_dev, current.st_ino) != (open_stat.st_dev, open_stat.st_ino)
                    or current.st_size < self.stream.tell()
                ):
                    self.close()
                    raise OSError("Журнал заменён или усечён")
            if self.stream is None:
                self.stream = self.path.open(encoding="utf-8")
                if self.skip_history:
                    self.stream.seek(0, 2)
                    self.skip_history = False
            if not collect_access_once(SOURCE, self.stream, self.output, self.status, audit=True):
                self.close()
        except OSError as error:
            save_reader_status(SOURCE, self.status, False, 0, error=str(error))


class Journal:
    """Keep the original observations on disk and stream a short analysis tail."""

    def __init__(self, directory):
        self.directory = directory
        self.paths = {name: directory / filename for name, filename in JOURNALS.items()}
        self.pending = {name: deque() for name in JOURNALS}
        self.inputs = {}
        for path in self.paths.values():
            path.touch()

    def __enter__(self):
        try:
            for name, path in self.paths.items():
                self.inputs[name] = path.open(encoding="utf-8")
        except OSError:
            self.__exit__()
            raise
        return self

    def __exit__(self, *_error):
        for stream in self.inputs.values():
            stream.close()

    def snapshot(self, decision_at):
        source = {"server_id": SOURCE, "directory": self.directory, "snapshot_lines": None}
        earliest = decision_at - LIVE_EVIDENCE_AGE
        for name, stream in self.inputs.items():
            items = self.pending[name]
            for line in stream:
                items.append((datetime.fromisoformat(json.loads(line)["observed_at"]), line))
            while items and items[0][0] < earliest:
                items.popleft()
            source[name] = [line for timestamp, line in items if earliest <= timestamp <= decision_at]
        return {"observed": True, "sources": [source]}


def probe(journal):
    attempted = now()
    probe_id = uuid4().hex
    try:
        with OPENER.open(
            Request(URL + PROBE_PATH, headers={"X-FloodWatch-Probe-Id": probe_id}), timeout=0.25,
        ) as response:
            ok = response.status == 204
    except (OSError, URLError):
        ok = False
    observed = now()
    journal.write(json.dumps({
        "server_id": SOURCE, "probe_id": probe_id, "ok": ok,
        "attempted_at": attempted.isoformat(), "observed_at": observed.isoformat(),
    }) + "\n")
    journal.flush()


class LiveSession:
    def __init__(self, runs_dir, threshold, analytics):
        self.threshold = threshold
        self.assess = analytics.new_assessor() if analytics is not None else None
        self.started_at = now()
        self.run_id = f"live-{self.started_at:%Y%m%dT%H%M%SZ}-{uuid4().hex[:8]}"
        self.path = runs_dir / self.run_id
        self.directory = self.path / SOURCE
        self.directory.mkdir(parents=True)
        config = nginx_config(SOURCE)
        (self.directory / "nginx-main.conf").write_text(config, encoding="utf-8")
        self.profile = {
            "name": PROFILE, "verified_at": self.started_at.isoformat(),
            "config_sha256": config_digest(SOURCE),
        }
        self.manifest = {
            "run_id": self.run_id, "origin": "local_nginx", "purpose": "live_nginx",
            "recording_profile": LIVE_RECORDING_PROFILE, "state": "collecting",
            "started_at": self.started_at.isoformat(), "ended_at": None,
            "decision_delay_seconds": DECISION_DELAY_SECONDS,
            "sources": [{"server_id": SOURCE, "directory": SOURCE, "coverage_profile": self.profile}],
        }
        write_run(self.path, self.manifest)
        self.lock = Lock()
        self.stopping = Event()
        self.thread = Thread(target=self.collect, name="floodwatch-live", daemon=True)
        self.windows = deque(maxlen=HISTORY_WINDOWS)
        self.error = None
        self.ended_at = None
        self.stop_requested_at = None

    def request_stop(self):
        if not self.stopping.is_set():
            self.stop_requested_at = now()
            self.stopping.set()

    def status(self):
        with self.lock:
            state = "failed" if self.error else "complete" if self.ended_at else "running"
            return {
                "available": nginx_ready(), "state": state, "run_id": self.run_id,
                "started_at": self.started_at, "ended_at": self.ended_at, "windows": list(self.windows),
                "error": self.error,
            }

    def collect(self):
        error = None
        try:
            self._collect(Journal(self.directory))
        except Exception:
            LOGGER.exception("Live run %s interrupted", self.run_id)
            error = "Наблюдение прервано. Проверьте журнал FloodWatch."
        ended = self.stop_requested_at or now()
        self.manifest.update(state="failed" if error else "complete", ended_at=ended.isoformat())
        try:
            write_run(self.path, self.manifest)
        except OSError:
            LOGGER.exception("Cannot finalize live run %s", self.run_id)
            error = "Не удалось записать завершение наблюдения."
        with self.lock:
            self.ended_at = ended
            self.error = error

    def _collect(self, journal):
        delay = DECISION_DELAY_SECONDS
        decision_at = window_start(self.started_at) + WINDOW_SIZE + timedelta(seconds=delay)
        step_index = 0
        with journal, journal.paths["access_lines"].open("a", encoding="utf-8") as access_out, \
                journal.paths["probe_lines"].open("a", encoding="utf-8") as probes, \
                (self.directory / "nginx_errors_observed.jsonl").open("a", encoding="utf-8") as error_out:
            access = LogReader(LOGS / "access.jsonl", access_out, journal.paths["reader_lines"])
            errors = LogReader(LOGS / "error.log", error_out, journal.paths["producer_status_lines"])
            try:
                while True:
                    if not self.stopping.is_set():
                        probe(probes)
                        access.read()
                        errors.read()
                    cutoff = self.stop_requested_at or now()
                    while decision_at <= cutoff:
                        frame = decision_frame(
                            journal.snapshot(decision_at), {SOURCE: self.profile},
                            self.started_at, cutoff, decision_at, delay,
                        )
                        step = window_step(frame_features(frame, self.path, self.manifest), step_index, self.threshold, self.assess)
                        store.save_step(self.run_id, step, self.threshold)
                        with self.lock:
                            self.windows.append({
                                **step, "run_id": self.run_id, "threshold": self.threshold,
                                "rule_version": RULE_VERSION,
                            })
                        step_index += 1
                        decision_at += WINDOW_SIZE
                    if self.stopping.is_set() and decision_at > self.stop_requested_at:
                        break
                    self.stopping.wait(min(POLL_SECONDS, max(0, (decision_at - now()).total_seconds())))
            finally:
                access.close()
                errors.close()


class LiveObservation:
    def __init__(self, runs_dir, threshold, analytics):
        self.runs_dir = runs_dir
        self.threshold = threshold
        self.analytics = analytics
        self.lock = Lock()
        self.session = None

    def status(self):
        with self.lock:
            session = self.session
        if session is None:
            return {
                "available": nginx_ready(), "state": "idle", "run_id": None, "started_at": None,
                "ended_at": None, "windows": [], "error": None,
            }
        return session.status()

    def owns(self, run_id):
        with self.lock:
            return self.session is not None and self.session.run_id == run_id

    def start(self):
        with self.lock:
            if self.session and self.session.thread.is_alive():
                raise NotReady("Наблюдение уже запущено")
            if not nginx_ready():
                raise NotReady("Сначала запустите локальный Nginx")
            self.session = LiveSession(self.runs_dir, self.threshold, self.analytics)
            self.session.thread.start()
            return self.session.status()

    def stop(self, expected=None):
        with self.lock:
            session = self.session
            if expected is not None and (session is None or session.run_id != expected):
                raise NotReady("Активное наблюдение не соответствует указанному прогону")
            if session:
                session.request_stop()
        if session:
            session.thread.join()
            return session.status()
        return self.status()
