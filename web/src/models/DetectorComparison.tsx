import { Database, Shield } from "@phosphor-icons/react";
import type { Decision } from "../shared/api";
import { decisionLabel, formatNumber, formatTime } from "../shared/format";

const methods = {
  threshold: "Порог 30",
  old_logistic: "Прежняя логистика",
  old_boosting: "Прежний бустинг",
  logistic: "Новая логистика",
  boosting: "Новый бустинг",
} as const;

type Method = keyof typeof methods;
type CohortKey = "synthetic" | "real_normal" | "real_flood";

interface Metrics {
  compared_windows: number;
  precision: number | null;
  recall: number | null;
  f1: number | null;
  decision_coverage: number | null;
  detected_episodes: number;
  missed_episodes: number;
  long_episode_count: number;
  long_detected_within_10_seconds: number;
  normal_exposure_source_hours: number;
  false_alerts_per_normal_source_hour: number | null;
  false_alert_legitimate_surge_episodes: number;
  episodes?: { episode_id: string; run_id: string; delay_seconds: number | null }[];
}

interface Partition {
  runs: number | string[];
  comparable_windows: number;
  positive_episodes: number;
}

export interface DetectorComparisonReport {
  schema: "floodwatch_detector_comparison_v1";
  model_version: string;
  partitions: Record<"train" | "validation" | "test", Partition>;
  cohorts: Record<CohortKey, { status: string; reason?: string; metrics?: Partial<Record<Method, Metrics>> | null }>;
  runtime: {
    method: string;
    mode: "comparison" | "alerts";
    admitted: boolean;
    threshold: number;
    reason: string | null;
  };
  example?: {
    run_id: string;
    window_start: string;
    request_count: number;
    label: string | number;
    traffic?: string;
    decisions: Partial<Record<Method, Decision>>;
  } | null;
}

const sources: [CohortKey, string][] = [
  ["synthetic", "Синтетический тест"],
  ["real_normal", "Реальные записи нормы"],
  ["real_flood", "Реальные эпизоды Flood"],
];
const parts = { train: "Обучение", validation: "Настройка", test: "Тест" } as const;
const decimal = new Intl.NumberFormat("ru-RU", { maximumFractionDigits: 3 });
const fraction = new Intl.NumberFormat("ru-RU", { style: "percent", maximumFractionDigits: 1 });
const number = (value?: number | null) => value == null ? "—" : decimal.format(value);
const percent = (value?: number | null) => value == null ? "—" : fraction.format(value);

function CohortTable({ metrics, title }: { metrics: NonNullable<DetectorComparisonReport["cohorts"][CohortKey]["metrics"]>; title: string }) {
  const compared = (Object.keys(methods) as Method[]).filter((key) => metrics[key]);
  const details = compared.some((key) => metrics[key]?.episodes?.length);
  return (
    <>
      <div className="comparison-scroll" tabIndex={0} role="region" aria-label={title}>
        <table className="report-table comparison-table">
          <thead><tr>
            <th scope="col">Метод</th>
            <th scope="col">Окна</th>
            <th scope="col">Precision</th><th scope="col">Recall</th><th scope="col">F1</th>
            <th scope="col">Найдено эпизодов</th>
            <th scope="col">За 10 с¹</th>
            <th scope="col">Ложных серий / ч</th>
            <th scope="col">На легальных пиках²</th>
          </tr></thead>
          <tbody>{compared.map((key) => {
            const item = metrics[key]!;
            const found = item.detected_episodes + item.missed_episodes;
            return <tr key={key}>
              <th scope="row">{methods[key]}</th>
              <td className="mono">{number(item.compared_windows)}</td>
              <td className="mono">{percent(item.precision)}</td>
              <td className="mono">{percent(item.recall)}</td>
              <td className="mono">{percent(item.f1)}</td>
              <td className="mono">{found ? `${item.detected_episodes} / ${found}` : "—"}</td>
              <td className="mono">{item.long_episode_count ? `${item.long_detected_within_10_seconds} / ${item.long_episode_count}` : "—"}</td>
              <td className="mono">{number(item.false_alerts_per_normal_source_hour)}</td>
              <td className="mono">{number(item.false_alert_legitimate_surge_episodes)}</td>
            </tr>;
          })}</tbody>
        </table>
      </div>
      <p className="quiet report-paragraph">
        ¹ Для эпизодов от 15 с. ² Ложные серии, начавшиеся на легальном пике.
        {" "}Норма с доступной оценкой: {number(metrics.threshold?.normal_exposure_source_hours)} ч.
      </p>
      {details && <details className="model-details">
        <summary>Задержка по эпизодам</summary>
        <dl className="report-facts">
          {compared.filter((key) => metrics[key]?.episodes?.length).map((key) => (
            <div key={key}><dt>{methods[key]}</dt><dd>{metrics[key]!.episodes!.map((episode) =>
              `${episode.run_id}/${episode.episode_id}: ${episode.delay_seconds == null ? "пропуск" : `${number(episode.delay_seconds)} с`}`
            ).join(" · ")}</dd></div>
          ))}
        </dl>
      </details>}
    </>
  );
}

export function DetectorComparison({ report }: { report: DetectorComparisonReport }) {
  const { runtime, example } = report;
  return (
    <div className="validation-view">
      <section className="panel model-panel">
        <div className="panel-title"><Shield size={20} aria-hidden="true" /><h2>Подключённый детектор</h2></div>
        <p className="report-paragraph"><strong>{runtime.method}</strong> · {runtime.mode === "alerts" ? "Модель создаёт тревоги" : "Режим сравнения"}. Версия <code title={report.model_version}>{report.model_version.slice(0, 12)}</code>.</p>
        <p className="quiet report-paragraph">
          Порог модели: {number(runtime.threshold)}.
          {runtime.mode === "comparison" && " Тревоги создаёт пороговое правило."}
          {runtime.reason && ` ${runtime.reason}`}
        </p>
      </section>
      {sources.map(([key, title]) => {
        const { metrics, reason } = report.cohorts[key];
        return <section className="panel model-panel" key={key} data-detector-cohort={key}>
          <div className="panel-title"><h2>{title}</h2></div>
          {reason && <p className="quiet report-paragraph">{reason}</p>}
          {metrics && Object.keys(metrics).length > 0 ? <CohortTable metrics={metrics} title={title} />
            : <p className="quiet report-paragraph">Метрики недоступны.</p>}
        </section>;
      })}
      <section className="panel model-panel">
        <div className="panel-title"><Database size={20} aria-hidden="true"/><h2>Состав синтетической выборки</h2></div>
        <table className="report-table">
          <thead><tr><th scope="col">Часть</th><th scope="col">Прогоны</th><th scope="col">Окна</th><th scope="col">Эпизоды</th></tr></thead>
          <tbody>{(Object.keys(parts) as (keyof typeof parts)[]).map((key) => {
            const item = report.partitions[key];
            return <tr key={key}><th scope="row">{parts[key]}</th>
              <td className="mono">{number(Array.isArray(item.runs) ? item.runs.length : item.runs)}</td>
              <td className="mono">{number(item.comparable_windows)}</td>
              <td className="mono">{number(item.positive_episodes)}</td>
            </tr>;
          })}</tbody>
        </table>
      </section>
      {example && <section className="panel model-panel">
        <div className="panel-title"><h2>Пример ошибки</h2></div>
        <p className="report-paragraph">
          {example.run_id} · {formatTime(example.window_start)} UTC · Запросов: {formatNumber(example.request_count)}.
          {" "}Метка: {example.traffic === "legitimate_surge" || example.label === "legitimate_surge" ? "легальный всплеск"
            : example.label === 0 || example.label === "background" ? "обычный фон"
            : example.label === 1 || example.label === "http_flood" || example.label === "attack" ? "HTTP Flood" : example.label}.
        </p>
        <dl className="report-facts">
          {(Object.keys(methods) as Method[]).map((method) => {
            const result = example.decisions[method];
            return result ? <div key={method}><dt>{methods[method]}</dt><dd>{decisionLabel[result]}</dd></div> : null;
          })}
        </dl>
      </section>}
    </div>
  );
}
