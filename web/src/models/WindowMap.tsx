import { useState } from "react";
import { Crosshair } from "@phosphor-icons/react";
import { decisionLabel, formatDate, formatNumber, formatTime } from "../shared/format";
import type { ReportPoint, TrafficKind } from "./reportTypes";

const kinds: Record<TrafficKind, string> = {
  background: "Обычный фон",
  legitimate_surge: "Легальный всплеск",
  http_flood: "HTTP Flood",
};
const ticks = [0, 1, 2, 3, 4];
const otherFeatures: Record<string, string> = {
  body_bytes_sum: "Сумма размеров ответов, байт",
  top_ip_share: "Доля запросов с самого частого IP",
  unique_paths: "Уникальные пути",
  top_path_share: "Доля самого частого пути",
  share_4xx: "Доля ответов 4xx",
  share_5xx: "Доля ответов 5xx",
  mean_request_time: "Средняя длительность запроса, с",
};

export function WindowMap({ points, total, threshold }: {
  points: ReportPoint[];
  total: number;
  threshold: number;
}) {
  const [selected, setSelected] = useState(0);
  const point = points[selected];
  const maxRequests = Math.ceil(Math.max(4, threshold, ...points.map((item) => item.request_count)) / 4) * 4;
  const maxIPs = Math.ceil(Math.max(4, ...points.map((item) => item.unique_ips)) / 4) * 4;
  const locations = new Map<string, number>();
  for (const [index, item] of points.entries()) {
    const key = `${item.request_count}:${item.unique_ips}:${item.traffic}`;
    if (!locations.has(key) || selected === index) locations.set(key, index);
  }

  return (
    <section className="panel model-panel" aria-labelledby="model-map">
      <div className="panel-title">
        <Crosshair size={20} aria-hidden="true" />
        <h2 id="model-map">Карта тестовых окон</h2>
      </div>
      {points.length === 0 ? <p className="quiet report-paragraph">Нет полных тестовых окон с независимой меткой.</p> : (
        <>
          <p className="quiet report-paragraph">
            {points.length < total
              ? `Показано ${formatNumber(points.length)} из ${formatNumber(total)} размеченных окон.`
              : `Размеченных окон: ${formatNumber(total)}.`}
            {" "}Вертикальная линия — порог по числу запросов: {formatNumber(threshold)}.
          </p>
          <div className="scatter-chart" role="group" aria-label="Запросы за 5 секунд и уникальные IP">
            <span className="scatter-y-name quiet">Уникальные IP</span>
            <div className="scatter-plot">
              {ticks.map((tick) => <span className="scatter-grid" key={tick} style={{ bottom: `${tick * 25}%` }}
                aria-hidden="true"><span className="mono">{formatNumber(tick * maxIPs / 4)}</span></span>)}
              <span className="scatter-threshold" style={{ left: `${threshold / maxRequests * 100}%` }} aria-hidden="true" />
              {[...locations.values()].map((index) => {
                const item = points[index];
                return (
                  <button type="button" className={`scatter-point point-${item.traffic}`} key={index}
                    style={{ left: `${item.request_count / maxRequests * 100}%`, bottom: `${item.unique_ips / maxIPs * 100}%` }}
                    aria-label={`${kinds[item.traffic]}. Запросов: ${formatNumber(item.request_count)}. Уникальных IP: ${formatNumber(item.unique_ips)}. ${formatTime(item.window_start)} UTC`}
                    aria-pressed={selected === index} onClick={() => setSelected(index)}>
                    <span aria-hidden="true" />
                  </button>
                );
              })}
              <div className="scatter-x-ticks mono" aria-hidden="true">
                {ticks.map((tick) => <span key={tick} style={{ left: `${tick * 25}%` }}>{formatNumber(tick * maxRequests / 4)}</span>)}
              </div>
            </div>
            <span className="scatter-x-name quiet">Запросы за 5 с</span>
          </div>
          <div className="scatter-legend" aria-label="Независимые метки окон">
            {Object.entries(kinds).map(([kind, label]) => (
              <span key={kind} className={`point-${kind}`}><i aria-hidden="true" />{label}</span>
            ))}
          </div>
          {point && (
            <div className="point-details">
              <label>
                Выбранное окно
                <select value={selected} onChange={(event) => setSelected(Number(event.target.value))}>
                  {points.map((item, index) => (
                    <option key={index} value={index}>{formatTime(item.window_start)} UTC · {kinds[item.traffic]} · {formatNumber(item.request_count)} запр.</option>
                  ))}
                </select>
              </label>
              <dl className="report-facts" aria-live="polite">
                <div><dt>Прогон</dt><dd className="mono">{point.run_id} · {point.server_id}</dd></div>
                <div><dt>Интервал</dt><dd>{formatDate(point.window_start)}, {formatTime(point.window_start)}–{formatTime(point.window_end)} UTC</dd></div>
                {point.decision_at && <div><dt>Решение принято</dt><dd>{formatTime(point.decision_at)} UTC</dd></div>}
                <div><dt>Значения</dt><dd>{formatNumber(point.request_count)} запр. · {formatNumber(point.unique_ips)} IP</dd></div>
                <div><dt>Метка</dt><dd>{kinds[point.traffic]}</dd></div>
                <div><dt>Порог</dt><dd>{decisionLabel[point.baseline]}</dd></div>
                <div><dt>Логистика</dt><dd>{point.logistic ? decisionLabel[point.logistic] : "Оценки нет"}</dd></div>
              </dl>
              {point.features && (
                <details className="model-details">
                  <summary>Другие признаки окна</summary>
                  <dl className="report-facts">
                    {Object.entries(otherFeatures).map(([field, label]) => (
                      <div key={field}><dt>{label}</dt><dd className="mono">
                        {point.features?.[field] == null ? "—" : formatNumber(point.features[field])}
                      </dd></div>
                    ))}
                  </dl>
                </details>
              )}
            </div>
          )}
        </>
      )}
    </section>
  );
}
