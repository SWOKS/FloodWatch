import { ChartBar, CaretDown } from "@phosphor-icons/react";
import type { ReplayWindow, SourceWindow } from "../shared/api";
import { coverageLabel, formatNumber, formatTime } from "../shared/format";

interface Props {
  frames: ReplayWindow[];
  sourceId: string;
  windowCount: number;
  threshold: number;
  selectedStep?: number;
  inspectWindow: (step: number) => void;
  emptyLabel?: string;
  live?: boolean;
}

const windowLabels = {
  confirmed: "Подтверждённое число",
  zero: "Подтверждённый ноль",
  observed: "Наблюдение при неполной записи",
  missing: "Счётчик недоступен",
};

function windowState(source?: SourceWindow): keyof typeof windowLabels {
  if (source?.request_count == null) return "missing";
  if (source.coverage !== "complete") return "observed";
  return source.request_count === 0 ? "zero" : "confirmed";
}

export function TrafficChart({ frames, sourceId, windowCount, threshold, selectedStep, inspectWindow, emptyLabel = "Запустите воспроизведение или откройте первый шаг.", live = false }: Props) {
  const points = frames.map((frame) => ({
    frame,
    source: frame.sources.find((source) => source.server_id === sourceId),
  }));
  const current = points.find(({ frame }) => frame.step === selectedStep);
  const summary = { complete: 0, partial: 0, unknown: 0, alerts: 0 };
  for (const { source } of points) {
    summary[source?.coverage ?? "unknown"]++;
    if (source?.decision === "alert") summary.alerts++;
  }
  const observed = points.reduce((maximum, { source }) => Math.max(maximum, source?.request_count ?? 0), 0);
  const scaleStep = Math.ceil(Math.max(20, observed) / 20) * 5;
  const scaleMax = scaleStep * 4;
  const slots = Math.max(windowCount, 1);
  const tickStride = Math.max(1, Math.ceil(slots / 9));
  const columns = {
    gridTemplateColumns: `repeat(${slots}, minmax(0, 1fr))`,
    columnGap: slots > 24 ? 0 : undefined,
  };
  const showThreshold = threshold <= scaleMax && frames.length > 0;

  return (
    <section className="panel chart-panel" aria-labelledby="traffic-title">
      <div className="panel-heading">
        <div className="panel-title">
          <ChartBar aria-hidden="true" size={19} />
          <h2 id="traffic-title">Завершённые запросы</h2>
        </div>
        <span className="quiet chart-unit">Запросов за 5 с</span>
      </div>

      <div className="chart-summary" aria-live="polite">
        <strong className="chart-number mono">
          {current?.source?.request_count == null ? "…" : formatNumber(current.source.request_count)}
        </strong>
        <div className="chart-caption quiet">
          <span>{current ? windowLabels[windowState(current.source)] : emptyLabel}</span>
          {current && <time className="mono" dateTime={current.frame.window_start}>{formatTime(current.frame.window_start)} UTC</time>}
        </div>
      </div>

      <div className="chart" role="group" aria-label={live ? "График запросов за последние окна" : "График запросов по открытым окнам"}>
        <div className="chart-main">
          <div className="chart-axis mono" aria-hidden="true">
            {[4, 3, 2, 1, 0].map((tick) => <span key={tick}>{formatNumber(tick * scaleStep)}</span>)}
          </div>
          <div className="plot">
            {[100, 75, 50, 25, 0].map((position) => (
              <div key={position} className="grid-line" aria-hidden="true" style={{ bottom: `${position}%` }} />
            ))}
            {showThreshold && (
              <div className="threshold-line" aria-hidden="true" style={{ bottom: `${threshold / scaleMax * 100}%` }} />
            )}
            <div className="bars" style={columns}>
              {points.map(({ frame, source }) => {
                const count = source?.request_count;
                const state = windowState(source);
                const label = `${formatTime(frame.window_start)} UTC. ${windowLabels[state]}${count == null ? "" : `, запросов ${formatNumber(count)}`}`;
                return (
                  <button type="button" className="bar-column" key={frame.step}
                    data-step={frame.step} data-window-state={state} aria-pressed={frame.step === selectedStep}
                    onClick={() => inspectWindow(frame.step)} aria-label={label} title={label}
                  >
                    <span className="window-marker" aria-hidden="true"
                      style={state === "confirmed" || state === "observed" ? { height: `${((count ?? 0) / scaleMax) * 100}%` } : undefined} />
                  </button>
                );
              })}
            </div>
          </div>
        </div>
        <div className="chart-x mono" aria-hidden="true"
          style={columns}>
          {points.map(({ frame }, index) => index % tickStride === 0 && (
            <span key={frame.step} style={{ gridColumn: index + 1 }}
              className={(index / tickStride) % 2 !== 0 ? "alternate-tick" : undefined}>
              {formatTime(frame.window_start)}
            </span>
          ))}
        </div>
      </div>

      <div className="chart-foot">
        <div className="legend" aria-label="Условные обозначения">
          <span><i className="legend-full" /> Подтверждённое число</span>
          <span><i className="legend-zero" /> Подтверждённый ноль</span>
          <span><i className="legend-partial" /> Неполное наблюдение</span>
          <span><i className="legend-missing">×</i> Пропуск</span>
          {showThreshold && <span><i className="legend-threshold" /> Порог</span>}
        </div>
        <span className="quiet mono">UTC</span>
      </div>
      {points.length > 0 && (
        <>
          <label className="window-picker">
            {live ? "Окно на графике" : "Просмотр открытого окна"}
            <span className="select-wrap">
              <select id="open-window" value={selectedStep} onChange={(event) => inspectWindow(Number(event.target.value))}>
                {points.map(({ frame, source }) => (
                  <option key={frame.step} value={frame.step}>
                    {formatTime(frame.window_start)} UTC · {source?.request_count == null ? "пропуск" : formatNumber(source.request_count)}
                  </option>
                ))}
              </select>
              <CaretDown aria-hidden="true" size={13} />
            </span>
          </label>
          <div className="window-overview">
            <h3>{live ? "Последние окна на графике" : "Открытые окна источника"}</h3>
            <dl className="window-summary">
              <div><dt>{live ? "Показано" : "Всего"}</dt><dd>{formatNumber(points.length)}</dd></div>
              <div><dt>Полные</dt><dd>{formatNumber(summary.complete)}</dd></div>
              <div><dt>Частичные</dt><dd>{formatNumber(summary.partial)}</dd></div>
              <div><dt>Полнота неизвестна</dt><dd>{formatNumber(summary.unknown)}</dd></div>
              <div><dt>Тревоги</dt><dd>{formatNumber(summary.alerts)}</dd></div>
            </dl>
          </div>
          <details className="chart-values">
            <summary>Значения графика <CaretDown aria-hidden="true" size={13} /></summary>
            <table>
              <caption className="sr-only">Завершённые запросы в окнах на графике</caption>
              <thead><tr><th scope="col">Начало окна, UTC</th><th scope="col">Полнота</th><th scope="col" className="numeric">Запросы</th></tr></thead>
              <tbody>
                {points.map(({ frame, source }) => (
                  <tr key={frame.step}>
                    <td className="mono">{formatTime(frame.window_start)}</td>
                    <td>{source ? coverageLabel[source.coverage] : "Нет данных"}</td>
                    <td className="numeric mono">{source?.request_count == null ? "Нет данных" : formatNumber(source.request_count)}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </details>
        </>
      )}
    </section>
  );
}
