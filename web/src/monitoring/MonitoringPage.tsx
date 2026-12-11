import { useCallback, useEffect, useRef, useState } from "react";
import {
  Archive, ArrowCounterClockwise, CalendarBlank, CaretDown, ChartLine, Database, Pause, Play, Pulse, SkipForward, WarningCircle,
} from "@phosphor-icons/react";
import { AlertHistory } from "./AlertHistory";
import { LivePanel } from "./LivePanel";
import { TrafficChart } from "./TrafficChart";
import { WindowDetails } from "./WindowDetails";
import { api, type AnalyticsStatus, type Catalog, type ReplayWindow, type Run, type RunDetail } from "../shared/api";
import { formatDate, message } from "../shared/format";
import { groupRecordings, recordingPresentation } from "./recordings";

function ReplayPanel({ run, sourceId, threshold, analytics }: {
  run: Run; sourceId: string; threshold: number; analytics?: AnalyticsStatus;
}) {
  const [detail, setDetail] = useState<RunDetail>();
  const [detailError, setDetailError] = useState("");
  const [detailRetry, setDetailRetry] = useState(0);
  const [frames, setFrames] = useState<ReplayWindow[]>([]);
  const [selectedStep, setSelectedStep] = useState<number | null>(null);
  const [playing, setPlaying] = useState(false);
  const [busy, setBusy] = useState(false);
  const [playError, setPlayError] = useState("");
  const [speed, setSpeed] = useState(1);
  const [alertRevision, setAlertRevision] = useState(0);
  const activeRequest = useRef<AbortController | null>(null);
  const total = detail?.window_count ?? 0;
  const count = frames.length;
  const newestFrame = frames.at(-1);
  const currentFrame = selectedStep === null ? newestFrame : frames[selectedStep];
  const currentThreshold = newestFrame?.threshold ?? threshold;
  const complete = total > 0 && count === total;

  useEffect(() => {
    const controller = new AbortController();
    api.detail(run.run_id, controller.signal)
      .then((result) => {
        if (controller.signal.aborted) return;
        setDetail(result);
        setDetailError("");
      })
      .catch((error: unknown) => {
        if (!controller.signal.aborted) setDetailError(message(error));
      });
    return () => controller.abort();
  }, [run.run_id, detailRetry]);

  useEffect(() => () => activeRequest.current?.abort(), []);

  const advance = useCallback(async (step: number) => {
    if (activeRequest.current || step >= total) return;
    const controller = new AbortController();
    activeRequest.current = controller;
    setBusy(true);
    setPlayError("");
    try {
      const frame = await api.window(run.run_id, step, controller.signal);
      if (controller.signal.aborted) return;
      setFrames((previous) => [...previous, frame]);
      if (frame.sources.some((source) => source.decision === "alert" || (source.analytics?.decision === "alert" && source.analytics.detector_mode !== "comparison"))) {
        setAlertRevision((value) => value + 1);
      }
      if (step + 1 === total) setPlaying(false);
    } catch (error: unknown) {
      if (controller.signal.aborted) return;
      setPlaying(false);
      setPlayError(message(error));
    } finally {
      if (activeRequest.current === controller) activeRequest.current = null;
      if (!controller.signal.aborted) setBusy(false);
    }
  }, [run.run_id, total]);

  useEffect(() => {
    if (!playing || busy || count >= total) return;
    const timer = window.setTimeout(() => { void advance(count); }, 5000 / speed);
    return () => window.clearTimeout(timer);
  }, [advance, busy, count, playing, speed, total]);

  function playOrPause() {
    if (playing) {
      setPlaying(false);
      return;
    }
    setSelectedStep(null);
    setPlaying(true);
    if (count === 0 || playError) void advance(count);
  }

  function rewind() {
    setPlaying(false);
    setFrames([]);
    setSelectedStep(null);
    setPlayError("");
  }

  function inspectWindow(step: number) {
    setPlaying(false);
    setSelectedStep(step);
  }

  const status = detailError ? "Ошибка записи"
    : !detail ? "Читаем запись…"
    : total === 0 ? "Нет завершённых окон"
    : complete ? "Воспроизведение завершено"
    : playing ? "Воспроизводится"
    : count ? "На паузе" : "Готово к запуску";

  return (
    <>
      <div className="playback panel" aria-label="Управление воспроизведением">
        <div className="playback-buttons">
          <button type="button" className="primary-button" onClick={playOrPause}
            disabled={!total || complete || (busy && !playing)}>
            {playing ? <Pause weight="fill" aria-hidden="true" size={17} /> : <Play weight="fill" aria-hidden="true" size={17} />}
            {playing ? "Пауза" : "Воспроизвести"}
          </button>
          <button type="button" className="control-button" onClick={() => { setSelectedStep(null); void advance(count); }}
            disabled={!total || playing || busy || complete}>
            <SkipForward aria-hidden="true" size={18} /> <span>Шаг</span>
          </button>
          <button type="button" className="control-button rewind-button" onClick={rewind}
            disabled={(!count && !playing && !playError) || busy} aria-label="Сначала" title="Сначала">
            <ArrowCounterClockwise aria-hidden="true" size={19} />
          </button>
        </div>

        <div className="progress">
          <div className="progress-caption">
            <span role="status">{status}</span>
            <span className="mono progress-count" aria-label={`Открыто окон ${count} из ${total}`}>{count} / {total}</span>
          </div>
          <div className="segments" aria-hidden="true" style={total > 24 ? { gap: 0 } : undefined}>
            {Array.from({ length: Math.max(total, 1) }, (_, index) => (
              <span key={index} className={index === count - 1 ? "current-segment" : index < count ? "played-segment" : ""} />
            ))}
          </div>
        </div>

        <div className="speed-picker">
          <label htmlFor="speed">Скорость</label>
          <div className="select-wrap">
            <select id="speed" value={speed} onChange={(event) => setSpeed(Number(event.target.value))}>
              <option value={1}>1×</option>
              <option value={2}>2×</option>
              <option value={5}>5×</option>
            </select>
            <CaretDown aria-hidden="true" size={13} />
          </div>
        </div>
      </div>

      {(detailError || playError) && (
        <div className="inline-error panel replay-error" role="alert">
          <WarningCircle aria-hidden="true" size={19} />
          <span>{detailError || playError}</span>
          <button type="button" className="text-button"
            onClick={detailError ? () => setDetailRetry((attempt) => attempt + 1) : () => { setSelectedStep(null); void advance(count); }}
            disabled={busy}>Повторить</button>
        </div>
      )}

      <div className="analytics-grid">
        <TrafficChart frames={frames} sourceId={sourceId} windowCount={total} threshold={currentThreshold}
          selectedStep={currentFrame?.step} inspectWindow={inspectWindow} />
        <WindowDetails frame={currentFrame} sourceId={sourceId} threshold={currentFrame?.threshold ?? currentThreshold} analytics={analytics} />
      </div>

      <AlertHistory runId={run.run_id} revision={alertRevision} threshold={currentThreshold} modelVersion={analytics?.model_version} modelMode={analytics?.detector_mode} />
    </>
  );
}

export default function MonitoringPage() {
  const [mode, setMode] = useState<"archive" | "live">("archive");
  const [catalog, setCatalog] = useState<Catalog>();
  const [analytics, setAnalytics] = useState<AnalyticsStatus>();
  const [runId, setRunId] = useState("");
  const [sourceId, setSourceId] = useState("");
  const [error, setError] = useState("");
  const [retry, setRetry] = useState(0);
  const [health, setHealth] = useState<"loading" | "ready" | "error">("loading");
  const run = catalog?.runs.find((item) => item.run_id === runId);
  const presentation = run && recordingPresentation(run);
  const { demo, archive } = groupRecordings(catalog?.runs ?? []);
  const inDemo = demo.some((item) => item.run_id === runId);

  useEffect(() => {
    const controller = new AbortController();
    api.health(controller.signal)
      .then(() => { if (!controller.signal.aborted) setHealth("ready"); })
      .catch(() => { if (!controller.signal.aborted) setHealth("error"); });
    api.analyticsStatus(controller.signal)
      .then((result) => { if (!controller.signal.aborted) setAnalytics(result); })
      .catch(() => { if (!controller.signal.aborted) setAnalytics(undefined); });
    api.catalog(controller.signal)
      .then((result) => {
        if (controller.signal.aborted) return;
        const { demo, archive } = groupRecordings(result.runs);
        const first = demo[0] ?? archive[0];
        setCatalog(result);
        setRunId(first?.run_id ?? "");
        setSourceId(first?.source_ids[0] ?? "");
        setError("");
      })
      .catch((error: unknown) => { if (!controller.signal.aborted) setError(message(error)); });
    return () => controller.abort();
  }, [retry]);

  function selectRun(id: string) {
    setRunId(id);
    setSourceId(catalog?.runs.find((item) => item.run_id === id)?.source_ids[0] ?? "");
  }

  async function openLiveArchive(id: string) {
    const result = await api.catalog(new AbortController().signal);
    const item = result.runs.find((entry) => entry.run_id === id);
    if (!item) throw new Error("Запись пока недоступна в архиве.");
    setCatalog(result);
    setRunId(id);
    setSourceId(item.source_ids[0]);
    setMode("archive");
  }

  return (
    <>
      <header className="topbar">
        <div className="shell topbar-content">
          <div className="wordmark"><span className="mark"><Pulse aria-hidden="true" size={23} weight="bold" /></span>FloodWatch</div>
          <div className="topbar-right">
            <a className="topbar-link" href="/models"><ChartLine aria-hidden="true" size={16} /> Модели и проверка</a>
            <span className={`health health-${health}`}>
              <Database aria-hidden="true" size={15} />
              {health === "ready" ? "PostgreSQL подключён" : health === "error" ? "Хранилище недоступно" : "Проверка PostgreSQL"}
            </span>
          </div>
        </div>
      </header>

      <main className="shell">
        <nav className="view-switch" aria-label="Источник данных">
          <button type="button" aria-pressed={mode === "archive"} onClick={() => setMode("archive")}>
            <Archive size={16} aria-hidden="true" /> Архивы
          </button>
          <button type="button" aria-pressed={mode === "live"} onClick={() => setMode("live")}>
            <Pulse size={16} aria-hidden="true" /> Живые источники
          </button>
        </nav>
        {mode === "live" ? (
          <>
            <div className="workspace-heading">
              <div className="heading-copy">
                <h1>Локальный Nginx</h1>
              </div>
            </div>
            <LivePanel analytics={analytics} threshold={catalog?.threshold ?? 30} openArchive={openLiveArchive} />
          </>
        ) : <>
        <div className="workspace-heading">
          <div className="heading-copy">
            <h1>Воспроизведение</h1>
            {run && presentation && (
              <div className="recording-context">
                <p className="recording-date quiet"><CalendarBlank aria-hidden="true" size={16} /> Запись от {formatDate(run.started_at)}</p>
                <p className="recording-purpose"><strong>{presentation.title}.</strong> {presentation.description}</p>
              </div>
            )}
          </div>
          {catalog && catalog.runs.length > 0 && (
            <div className="recording-pickers">
              {demo.length > 0 && (
                <label>
                  Основной прогон
                  <span className="select-wrap">
                    <select id="demo-run" value={inDemo ? runId : ""} onChange={(event) => selectRun(event.target.value)}>
                      {!inDemo && <option value="" disabled>Выбран технический архив</option>}
                      {demo.map((item) => <option value={item.run_id} key={item.run_id}>{recordingPresentation(item).title}</option>)}
                    </select>
                    <CaretDown aria-hidden="true" size={15} />
                  </span>
                </label>
              )}
              <label>
                Источник Nginx
                <span className="select-wrap">
                  <select id="nginx-source" value={sourceId} onChange={(event) => setSourceId(event.target.value)}>
                    {run?.source_ids.map((id) => <option value={id} key={id}>{id}</option>)}
                  </select>
                  <CaretDown aria-hidden="true" size={15} />
                </span>
              </label>
            </div>
          )}
        </div>

        {archive.length > 0 && (
          <details className="recording-archive panel">
            <summary><Archive aria-hidden="true" size={16} /> Технический архив <CaretDown aria-hidden="true" size={14} /></summary>
            <div className="archive-list">
              {archive.map((item) => {
                const entry = recordingPresentation(item);
                return (
                  <button type="button" className="archive-entry" key={item.run_id} value={item.run_id}
                    aria-pressed={runId === item.run_id} onClick={() => selectRun(item.run_id)}>
                    <strong>{entry.title}</strong>
                    <span className="quiet">{entry.description}</span>
                  </button>
                );
              })}
            </div>
          </details>
        )}

        {error && (
          <div className="inline-error panel load-panel" role="alert">
            <WarningCircle aria-hidden="true" size={19} />
            <span>{error}</span>
            <button type="button" className="text-button" onClick={() => setRetry((attempt) => attempt + 1)}>Повторить</button>
          </div>
        )}
        {!catalog && !error && <p className="load-panel panel quiet" role="status">Загружаем записанные прогоны…</p>}
        {catalog?.runs.length === 0 && <p className="load-panel panel quiet">Добавьте завершённый прогон с журналом наблюдений в каталог data/lab.</p>}
        {run && catalog && <ReplayPanel key={runId} run={run} sourceId={sourceId} threshold={catalog.threshold} analytics={analytics} />}
        </>}
      </main>
    </>
  );
}
