import { useEffect, useRef, useState } from "react";
import { Archive, Play, Stop, WarningCircle } from "@phosphor-icons/react";
import { AlertHistory } from "./AlertHistory";
import { TrafficChart } from "./TrafficChart";
import { WindowDetails } from "./WindowDetails";
import { api, type AnalyticsStatus, type LiveStatus } from "../shared/api";
import { formatNumber, formatTime, message } from "../shared/format";

const SOURCE = "local-nginx";

export function LivePanel({ analytics, threshold, openArchive }: {
  analytics?: AnalyticsStatus;
  threshold: number;
  openArchive: (id: string) => Promise<void>;
}) {
  const [status, setStatus] = useState<LiveStatus>();
  const [error, setError] = useState("");
  const [working, setWorking] = useState(false);
  const [selected, setSelected] = useState<number>();
  const request = useRef<AbortController | null>(null);
  const changing = useRef(false);

  useEffect(() => {
    const controller = new AbortController();
    let next: ReturnType<typeof setTimeout>;
    const refresh = async () => {
      if (!changing.current) {
        try {
          const result = await api.live(controller.signal);
          if (!changing.current && !controller.signal.aborted) {
            setStatus(result);
            setError("");
          }
        } catch (reason) {
          if (!controller.signal.aborted && !changing.current) setError(message(reason));
        }
      }
      if (!controller.signal.aborted) next = setTimeout(refresh, 1500);
    };
    void refresh();
    return () => {
      controller.abort();
      clearTimeout(next);
      request.current?.abort();
    };
  }, []);

  async function act(action: "start" | "stop") {
    const controller = new AbortController();
    request.current = controller;
    changing.current = true;
    setWorking(true);
    setError("");
    try {
      const result = action === "start"
        ? await api.liveStart(controller.signal)
        : await api.liveStop(status!.run_id!, controller.signal);
      if (!controller.signal.aborted) {
        setStatus(result);
        setSelected(undefined);
      }
    } catch (reason) {
      if (!controller.signal.aborted) setError(message(reason));
    } finally {
      changing.current = false;
      if (!controller.signal.aborted) setWorking(false);
    }
  }

  const frames = status?.windows ?? [];
  const newest = frames.at(-1);
  const current = frames.find((frame) => frame.step === selected) ?? newest;
  const running = status?.state === "running";
  const waitingText = running ? "Ожидаем первое закрытое окно." : "Начните наблюдение, чтобы увидеть окна.";
  const stateText = status ?
    running ? (status.available ? "Наблюдение идёт" : "Источник недоступен. Наблюдение продолжается")
      : status.state === "complete" ? "Запись завершена"
      : status.state === "failed" ? "Наблюдение прервано"
      : status.available ? "Готов к наблюдению" : "Ожидаем локальный Nginx"
    : "Проверяем источник";

  return (
    <>
      <section className="panel live-controls" aria-label="Управление наблюдением">
        <div>
          <strong data-live-state={status?.state} role="status">{stateText}</strong>
          <p className="quiet">{status?.started_at ? `Начало ${formatTime(status.started_at)} UTC · ${status.run_id}` : "127.0.0.1:8094 · окно 5 с · решение через 2 с"}</p>
          {newest && <p className="quiet">Закрыто за сеанс: {formatNumber(newest.step + 1)} · Последнее окно: {formatTime(newest.window_start)} UTC</p>}
        </div>
        <div className="live-actions">
          {status?.state === "complete" && status.run_id && (
            <button type="button" className="control-button" onClick={() =>
              void openArchive(status.run_id!).catch((reason) => setError(message(reason)))}>
              <Archive size={16} aria-hidden="true" /> Открыть архив
            </button>
          )}
          {running ?
            <button type="button" className="control-button" disabled={working} onClick={() => void act("stop")}>
              <Stop size={16} aria-hidden="true" /> Остановить наблюдение
            </button> :
            <button type="button" className="primary-button" disabled={working || !status?.available} onClick={() => void act("start")}>
              <Play size={16} aria-hidden="true" /> Начать наблюдение
            </button>}
        </div>
      </section>
      {(error || status?.error) && (
        <p className="inline-error panel load-panel" role="alert">
          <WarningCircle size={18} aria-hidden="true" /> {error || status?.error}
        </p>
      )}
      <div className="analytics-grid">
        <TrafficChart frames={frames} sourceId={SOURCE} windowCount={frames.length} threshold={newest?.threshold ?? threshold}
          selectedStep={current?.step} inspectWindow={setSelected} emptyLabel={waitingText} live />
        <WindowDetails frame={current} sourceId={SOURCE} threshold={current?.threshold ?? threshold} analytics={analytics} />
      </div>
      {status?.run_id && (
        <AlertHistory key={status.run_id} runId={status.run_id} revision={newest?.step ?? -1}
          threshold={newest?.threshold ?? threshold} modelVersion={analytics?.model_version} modelMode={analytics?.detector_mode} />
      )}
    </>
  );
}
