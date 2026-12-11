import { useEffect, useState } from "react";
import { Archive, CaretLeft, CaretRight, WarningCircle } from "@phosphor-icons/react";
import { api, type Alert, type AnalyticalAlert, type AnalyticsStatus } from "../shared/api";
import { formatDate, formatNumber, formatTime, message } from "../shared/format";

const PAGE_SIZE = 8;

export function AlertHistory({ runId, revision, threshold, modelVersion, modelMode }: {
  runId: string; revision: number; threshold: number; modelVersion?: string | null;
  modelMode?: AnalyticsStatus["detector_mode"];
}) {
  const [alerts, setAlerts] = useState<Alert[]>();
  const [analyticalAlerts, setAnalyticalAlerts] = useState<AnalyticalAlert[]>();
  const [analyticalError, setAnalyticalError] = useState("");
  const [error, setError] = useState("");
  const [retry, setRetry] = useState(0);
  const [page, setPage] = useState(0);
  const [allThresholds, setAllThresholds] = useState(false);

  useEffect(() => {
    const controller = new AbortController();
    api.alerts(runId, controller.signal)
      .then(({ alerts }) => {
        if (controller.signal.aborted) return;
        setAlerts(alerts);
        setError("");
      })
      .catch((error: unknown) => {
        if (!controller.signal.aborted) setError(message(error));
      });
    return () => controller.abort();
  }, [runId, revision, retry]);

  useEffect(() => {
    if (!modelVersion) return;
    const controller = new AbortController();
    api.analyticalAlerts(runId, controller.signal)
      .then(({ alerts }) => {
        if (controller.signal.aborted) return;
        setAnalyticalAlerts(alerts);
        setAnalyticalError("");
      })
      .catch((error: unknown) => {
        if (!controller.signal.aborted) setAnalyticalError(message(error));
      });
    return () => controller.abort();
  }, [runId, modelVersion, revision, retry]);

  const visibleAlerts = alerts?.filter((alert) => allThresholds || alert.threshold === threshold);
  const hasOtherThresholds = alerts?.some((alert) => alert.threshold !== threshold);
  const total = visibleAlerts?.length ?? 0;
  const lastPage = Math.max(0, Math.ceil(total / PAGE_SIZE) - 1);
  const currentPage = Math.min(lastPage, page);

  return (
    <section className="panel history-panel" aria-labelledby="history-title">
      <div className="panel-heading history-heading">
        <div>
          <div className="panel-title">
            <Archive aria-hidden="true" size={19} />
            <h2 id="history-title">Сохранённые тревоги</h2>
          </div>
          <p className="quiet history-caption">История прогона по всем источникам. {allThresholds ? "Все пороги." : `Текущий порог: ${formatNumber(threshold)}.`}</p>
        </div>
        <div className="history-controls">
          {(hasOtherThresholds || allThresholds) && (
            <label className="history-filter">
              <input type="checkbox" checked={allThresholds} onChange={(event) => {
                setAllThresholds(event.target.checked);
                setPage(0);
              }} />
              Все пороги
            </label>
          )}
          {alerts && <span className="history-total mono" aria-label={`Тревог в истории: ${formatNumber(total)}`}>{formatNumber(total)}</span>}
        </div>
      </div>
      {error && (
        <div className="inline-error" role="alert">
          <WarningCircle aria-hidden="true" size={18} />
          <span>{error}</span>
          <button type="button" className="text-button" onClick={() => setRetry((value) => value + 1)}>Повторить</button>
        </div>
      )}
      {!error && !alerts && <p className="quiet history-empty" role="status">Загружаем историю из PostgreSQL…</p>}
      {visibleAlerts && total === 0 && !error && (
        <p className="quiet history-empty">
          {hasOtherThresholds ? "Для текущего порога тревог пока нет. Можно показать все пороги." : "У этого прогона пока нет сохранённых тревог."}
        </p>
      )}
      {visibleAlerts && total > 0 && (
        <table className="history-table">
          <caption className="sr-only">Сохранённые тревоги текущего прогона</caption>
          <thead>
            <tr>
              <th scope="col">Время решения, UTC</th>
              <th scope="col">Источник</th>
              <th scope="col" className="numeric">Запросы</th>
              <th scope="col" className="numeric">Порог</th>
            </tr>
          </thead>
          <tbody>
            {visibleAlerts.slice(currentPage * PAGE_SIZE, (currentPage + 1) * PAGE_SIZE).map((alert) => (
              <tr key={`${alert.server_id}/${alert.window_start}/${alert.rule_version}/${alert.threshold}`}>
                <td className="mono" data-label="Решение, UTC">
                  <time dateTime={alert.decision_at} title={formatDate(alert.decision_at)}>{formatTime(alert.decision_at)}</time>
                </td>
                <td className="mono" data-label="Источник">{alert.server_id}</td>
                <td className="numeric mono" data-label="Запросы">{formatNumber(alert.request_count)}</td>
                <td className="numeric mono quiet" data-label="Порог" title={alert.rule_version}>{formatNumber(alert.threshold)}</td>
              </tr>
            ))}
          </tbody>
        </table>
      )}
      {lastPage > 0 && (
        <div className="pagination">
          <button type="button" disabled={currentPage === 0} aria-label="Предыдущая страница тревог"
            onClick={() => setPage(currentPage - 1)}><CaretLeft aria-hidden="true" /></button>
          <span className="mono quiet">{currentPage + 1} / {lastPage + 1}</span>
          <button type="button" disabled={currentPage >= lastPage} aria-label="Следующая страница тревог"
            onClick={() => setPage(currentPage + 1)}><CaretRight aria-hidden="true" /></button>
        </div>
      )}
      {modelVersion && (modelMode !== "comparison" || !!analyticalAlerts?.length || analyticalError) && (
        <div className="coverage-section">
          <h3>{modelMode ? "Тревоги модели" : "Тревоги логистической регрессии"}</h3>
          {analyticalError && <p className="quiet rule-copy" role="alert">{analyticalError}</p>}
          {!analyticalError && !analyticalAlerts && <p className="quiet rule-copy">Загружаем историю модели…</p>}
          {analyticalAlerts?.length === 0 && <p className="quiet rule-copy">Тревог модели пока нет.</p>}
          {!!analyticalAlerts?.length && (
            <table className="history-table">
              <caption className="sr-only">Сохранённые тревоги модели</caption>
              <thead><tr><th scope="col">Время решения, UTC</th><th scope="col">Источник</th></tr></thead>
              <tbody>
                {analyticalAlerts.map((item) => (
                  <tr key={`${item.server_id}/${item.decision_at}`}>
                    <td data-label="Решение, UTC">{formatTime(item.decision_at)}</td>
                    <td data-label="Источник">{item.server_id}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          )}
        </div>
      )}
    </section>
  );
}
