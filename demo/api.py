"""One local FastAPI process serves both the frontend and the replay API."""

from contextlib import asynccontextmanager
from functools import lru_cache
import logging
import json
import os
from pathlib import Path
from typing import Annotated

from fastapi import FastAPI, HTTPException, Path as PathParameter, Request
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
import psycopg

from . import store
from .analytics.report import report_payload
from .analytics.runtime import load_analytics, status
from .live import LiveObservation, NotReady
from .replay import (
    DEFAULT_RUNS_DIR,
    DEFAULT_THRESHOLD,
    PROJECT_DIR,
    RULE_VERSION,
    positive_threshold,
    replay_steps,
    run_catalog,
)


LOGGER = logging.getLogger(__name__)
WEB_DIST = PROJECT_DIR / "web" / "dist"
API = "/api/v1"


def create_app(
    runs_dir: Path, threshold: str | int, artifact: Path | None = None, model_report: Path | None = None,
    detector_artifact: Path | None = None, detector_mode: str = "comparison",
) -> FastAPI:
    threshold = positive_threshold(threshold)
    analytics = load_analytics(artifact)
    detector = None
    detector_error = None
    if detector_artifact is not None:
        try:
            from .analytics.detector_runtime import load_detector
            detector = load_detector(detector_artifact, detector_mode, analytics)
            analytics = detector
        except Exception:
            LOGGER.exception("Не удалось загрузить локальную модель детектора")
            detector_error = "Модель недоступна. Проверьте конфигурацию и файлы эксперимента."
    live = LiveObservation(runs_dir, threshold, analytics)

    @asynccontextmanager
    async def lifespan(_app):
        store.initialize()
        try:
            yield
        finally:
            live.stop()

    app = FastAPI(title="FloodWatch v1.1", lifespan=lifespan)

    @app.exception_handler(psycopg.Error)
    async def database_error(_request: Request, error: psycopg.Error):
        LOGGER.error("PostgreSQL error: %s", error)
        return JSONResponse(status_code=503, content={"detail": "Хранилище PostgreSQL недоступно"})

    @lru_cache(maxsize=4)
    def cached_steps(run_path):
        assess = analytics.new_assessor() if analytics is not None else None
        return replay_steps(run_path, threshold, assess)

    def find_run(run_id):
        run = run_catalog(runs_dir).get(run_id)
        if run is None:
            raise HTTPException(status_code=404, detail="Записанный прогон не найден")
        return run

    def read_steps(run):
        try:
            return cached_steps(run.path)
        except (OSError, ValueError, TypeError, KeyError, IndexError) as error:
            LOGGER.warning("Не удалось прочитать запись %s: %s", run.run_id, error)
            raise HTTPException(status_code=422, detail="Не удалось прочитать окна записи") from error

    @app.get(f"{API}/health")
    def health():
        store.check_connection()
        return {"status": "ok", "storage": "postgresql"}

    @app.get(f"{API}/analytics")
    def analytics_status():
        result = status(analytics)
        if detector_error:
            return {**result, "detector_mode": "unavailable", "detector_reason": detector_error}
        return result

    @app.get(f"{API}/detector-comparison")
    def detector_comparison():
        if detector is None:
            return {"status": "unavailable", "reason": detector_error or "Сравнение детекторов не подключено"}
        return JSONResponse({
            **detector.report,
            "runtime": {
                "mode": detector.mode,
                "admitted": detector.admitted,
                "method": detector.status()["detector_method"],
                "threshold": detector.cutoff,
                "reason": detector.status()["detector_reason"],
            },
        }, headers={"Cache-Control": "no-cache"})

    @app.get(f"{API}/model-report")
    def frozen_model_report():
        if model_report is None:
            return {"status": "unavailable", "reason": "Отчёт ещё не подключён"}
        try:
            report = report_payload(json.loads(model_report.read_text(encoding="utf-8")))
            return JSONResponse(report, headers={"Cache-Control": "no-cache"})
        except (OSError, ValueError):
            LOGGER.warning("Не удалось прочитать замороженный отчёт %s", model_report, exc_info=True)
            return {"status": "unavailable", "reason": "Отчёт недоступен. Проверьте файл эксперимента."}

    @app.get(f"{API}/live")
    def live_status():
        return live.status()

    @app.post(f"{API}/live/start", status_code=201)
    def live_start():
        try:
            return live.start()
        except NotReady as error:
            raise HTTPException(status_code=409, detail=str(error)) from error

    @app.post(f"{API}/live/stop")
    def live_stop(run_id: str | None = None):
        try:
            return live.stop(run_id)
        except NotReady as error:
            raise HTTPException(status_code=409, detail=str(error)) from error

    @app.get(f"{API}/runs")
    def runs():
        catalog = sorted(run_catalog(runs_dir).values(), key=lambda run: (run.started_at, run.run_id), reverse=True)
        return {
            "runs": [run.summary() for run in catalog],
            "threshold": threshold,
            "rule_version": RULE_VERSION,
        }

    @app.get(f"{API}/runs/{{run_id}}")
    def run_detail(run_id: str):
        run = find_run(run_id)
        return {**run.summary(), "window_count": len(read_steps(run))}

    @app.post(f"{API}/runs/{{run_id}}/windows/{{step}}")
    def visit_window(run_id: str, step: Annotated[int, PathParameter(ge=0)]):
        result = read_steps(find_run(run_id))
        if step >= len(result):
            raise HTTPException(status_code=404, detail="Окно вне записи")
        window = result[step]
        store.save_step(run_id, window, threshold)
        return {"run_id": run_id, **window, "threshold": threshold, "rule_version": RULE_VERSION}

    @app.get(f"{API}/runs/{{run_id}}/alerts")
    def alerts(run_id: str):
        if not live.owns(run_id):
            find_run(run_id)
        return {"alerts": store.list_alerts(run_id)}

    @app.get(f"{API}/runs/{{run_id}}/analytics/alerts")
    def analytics_alerts(run_id: str):
        if not live.owns(run_id):
            find_run(run_id)
        return {"alerts": store.list_analytics_alerts(run_id, analytics.version) if analytics is not None else []}

    @app.get("/", include_in_schema=False)
    @app.get("/models", include_in_schema=False)
    def frontend():
        index = WEB_DIST / "index.html"
        if not index.is_file():
            raise HTTPException(status_code=503, detail="Соберите веб-интерфейс командой npm run build в папке web")
        return FileResponse(index, headers={"Cache-Control": "no-cache"})

    app.mount("/assets", StaticFiles(directory=WEB_DIST / "assets", check_dir=False), name="assets")
    return app


def configured_artifact():
    value = os.environ.get("FLOODWATCH_ANALYTICS_ARTIFACT")
    return Path(value) if value else None


app = create_app(
    Path(os.environ.get("FLOODWATCH_RUNS_DIR", DEFAULT_RUNS_DIR)),
    os.environ.get("FLOODWATCH_THRESHOLD", DEFAULT_THRESHOLD),
    configured_artifact(),
    model_report=Path(value) if (value := os.environ.get("FLOODWATCH_MODEL_REPORT")) else None,
    detector_artifact=Path(value) if (value := os.environ.get("FLOODWATCH_DETECTOR_ARTIFACT")) else None,
    detector_mode=os.environ.get("FLOODWATCH_DETECTOR_MODE", "comparison"),
)
