import { useState } from "react";
import { ChartLine, Clock, Database, Shield } from "@phosphor-icons/react";
import { formatDate, formatNumber, formatTime } from "../shared/format";
import type { DetectorMetrics, OfflineInventory, OfflineReport, OfflineSlice, PilotReport } from "./reportTypes";

const decimals = new Intl.NumberFormat("ru-RU", { maximumFractionDigits: 3 });
const fractions = new Intl.NumberFormat("ru-RU", { style: "percent", maximumFractionDigits: 1 });
const number = (value: number | null | undefined) => value == null ? "—" : decimals.format(value);
const percent = (value: number | null | undefined) => value == null ? "—" : fractions.format(value);

function ComparisonTable({ columns, rows, label }: {
  columns: string[];
  rows: [string, string[]][];
  label: string;
}) {
  return (
    <table className="report-table validation-table" aria-label={label}>
      <thead><tr><th scope="col">Метрика</th>
        {columns.map((column) => <th key={column} scope="col">{column}</th>)}
      </tr></thead>
      <tbody>{rows.map(([name, values]) => (
        <tr key={name}><th scope="row">{name}</th>
          {values.map((value, index) => <td key={columns[index]} className="mono">{value}</td>)}
        </tr>
      ))}</tbody>
    </table>
  );
}

function Facts({ rows }: { rows: [string, string][] }) {
  return <dl className="report-facts">{rows.map(([label, value]) => (
    <div key={label}><dt>{label}</dt><dd className="mono">{value}</dd></div>
  ))}</dl>;
}

const pilotNames: Record<string, string> = { pauses: "Паузы", mixed: "Микс", peaks: "Пики" };

export function PilotView({ pilot }: { pilot: PilotReport }) {
  const { profiles, threshold, example } = pilot;
  const rows: [string, (profile: PilotReport["profiles"][number]) => string][] = [
    ["Длительность записи, с", (p) => number(Math.round(p.duration_seconds))],
    ["Сверенные запросы", (p) => formatNumber(p.verified_requests)],
    ["Всего окон", (p) => formatNumber(p.observed_windows)],
    ["Полные окна", (p) => number(p.coverage.complete ?? 0)],
    ["Неполные окна", (p) => number(p.coverage.partial ?? 0)],
    ["Неизвестная полнота", (p) => number(p.coverage.unknown ?? 0)],
    ["Без счётчика запросов", (p) => number(p.missing_request_count_windows)],
    ["Подтверждённая тишина", (p) => number(p.classes.confirmed_zero)],
    ["Обычная активность выше нуля", (p) => number(p.classes.nonzero_background)],
    ["Законные всплески", (p) => number(p.classes.legitimate_surge)],
    [`Запросов ≥ ${threshold}, полные окна`, (p) => number(p.at_or_above_threshold_by_coverage.complete ?? 0)],
    [`Запросов ≥ ${threshold}, все окна с показанием`, (p) => number(
      Object.values(p.at_or_above_threshold_by_coverage).reduce((sum, count) => sum + count, 0)
    )],
    ["Окна с ложной тревогой", (p) => number(p.false_alert_windows)],
    ["Серии ложных тревог", (p) => number(p.false_alert_series)],
    ["Размеченный фон с оценкой, ч", (p) => number(p.comparable_exposure_hours)],
    ["Ложные серии за час", (p) => number(p.false_alert_series_per_hour)],
  ];
  const features: Record<string, string> = {
    request_count: "Запросы", unique_ips: "Уникальные IP", unique_paths: "Уникальные пути",
    body_bytes_sum: "Сумма размеров ответов, байт", top_ip_share: "Доля запросов с самого частого IP",
    top_path_share: "Доля самого частого пути", share_4xx: "Доля ответов 4xx",
    share_5xx: "Доля ответов 5xx", mean_request_time: "Средняя длительность запроса, с",
  };
  return (
    <div className="model-grid">
      <section className="panel model-panel">
        <div className="panel-title"><Database size={20} aria-hidden="true" /><h2>Пилот нормального трафика</h2></div>
        <p className="quiet report-paragraph">Группа разработки <code>{pilot.group}</code> включает три связанных прогона Nginx.</p>
        <ComparisonTable label="Профили пилота" columns={profiles.map(({ profile }) => pilotNames[profile] ?? profile)}
          rows={rows.map(([label, render]) => [label, profiles.map(render)])} />
        <p className="quiet report-paragraph">Соседние окна с тревогой одного источника образуют одну серию.</p>
      </section>
      <section className="panel model-panel">
        <div className="panel-title"><Shield size={20} aria-hidden="true" /><h2>Пример законного всплеска</h2></div>
        <Facts rows={[
          ["Прогон", example.run_id],
          ["Источник", example.server_id],
          ["Интервал", `${formatDate(example.window_start)}, ${formatTime(example.window_start)}–${formatTime(example.window_end)} UTC`],
          ["Решение принято", `${formatTime(example.decision_at)} UTC`],
          ["Клиентская метка", "Законный всплеск"],
          ["Пороговое правило", `Тревога · ${number(example.features.request_count)} ≥ ${threshold}`],
          ...Object.entries(features).map(([field, label]): [string, string] => [label, number(example.features[field])]),
        ]} />
        <p className="quiet report-paragraph">Для этого окна рассчитано решение порогового правила. Реальных положительных эпизодов в пилоте нет.</p>
      </section>
    </div>
  );
}

const methods = ["count_threshold", "logistic", "boosting"] as const;

function OfflineDetector({ detector, threshold }: { detector: OfflineSlice["detector"]; threshold: number }) {
  const columns = [`Порог ${number(threshold)}`, "Логистика", "Бустинг"];
  const rows: [string, (metric: DetectorMetrics) => string][] = [
    ["Общие сравнимые окна", (m) => number(m.compared_windows)],
    ["Доля окон с доступной оценкой", (m) => percent(m.decision_coverage)],
    ["Доля верных тревог (precision)", (m) => percent(m.precision)],
    ["Доля обнаруженных окон Flood (recall)", (m) => percent(m.recall)],
    ["Обнаруженные эпизоды", (m) => `${m.detected_episodes} / ${m.episode_count}`],
    ["Пропущенные эпизоды", (m) => number(m.missed_episodes)],
    ["Эпизоды от 15 с, найденные за 10 с", (m) => `${m.long_detected_within_10_seconds} / ${m.long_episode_count}`],
    ["Сопоставимый нормальный фон, ч", (m) => number(m.normal_exposure_source_hours)],
    ["Серии ложных тревог", (m) => number(m.false_alert_episodes)],
    ["Ложные серии за час", (m) => number(m.false_alerts_per_normal_source_hour)],
    ["Ложные серии на законных всплесках", (m) => number(m.false_alert_legitimate_surge_episodes)],
  ];
  const episodes = detector.count_threshold.episodes;
  return (
    <section className="panel model-panel">
      <div className="panel-title"><Shield size={20} aria-hidden="true" /><h2>Детектор закрытого окна</h2></div>
      <ComparisonTable label="Сравнение детекторов" columns={columns}
        rows={rows.map(([label, render]) => [label, methods.map((method) => {
          const metric = detector[method];
          return metric ? render(metric) : "—";
        })])} />
      {episodes.length > 0 && (
        <details className="model-details">
          <summary>Задержка обнаружения отдельных эпизодов, с</summary>
          <ComparisonTable label="Задержка по эпизодам" columns={columns}
            rows={episodes.map((episode) => [
              `${episode.run_id} · ${formatTime(episode.started_at)} UTC`,
              methods.map((method) => number(detector[method]?.episodes.find((item) =>
                item.run_id === episode.run_id && item.server_id === episode.server_id && item.started_at === episode.started_at
              )?.delay_seconds)),
            ])} />
        </details>
      )}
    </section>
  );
}

export function OfflineContinuation({ continuation }: { continuation: OfflineSlice["continuation"] }) {
  const { model, persistence, development_frequency: frequency } = continuation.brier;
  const verdict = model == null || persistence == null || frequency == null ? "Сравнение неполное."
    : model < persistence && model < frequency ? "На этой выборке модель превзошла обе базы."
    : model > Math.min(persistence, frequency) ? "На этой выборке модель уступила как минимум одной из баз."
    : "На этой выборке модель сравнялась с лучшей базой.";
  return (
    <section className="panel model-panel">
      <div className="panel-title"><Clock size={20} aria-hidden="true" /><h2>Продолжение того же эпизода</h2></div>
      <p className="quiet report-paragraph">Горизонт от +25 до +30 с после решения. Общие случаи: {number(continuation.common_target_windows)} из {number(continuation.detector_alert_windows)} тревог детектора. Продолжение: {number(continuation.positive_targets)}. Прекращение: {number(continuation.negative_targets)}.</p>
      <ComparisonTable label="Сравнение прогнозов продолжения" columns={["Brier score ↓"]} rows={[
        ["Модель", [number(model)]],
        ["Перенос текущей тревоги", [number(persistence)]],
        ["Постоянная частота из данных разработки", [number(frequency)]],
      ]} />
      <p className="quiet report-paragraph">{verdict}</p>
      <h3 data-report-forecast="blocked">Прогноз не допущен</h3>
    </section>
  );
}

export function OfflineOnset({ onset }: { onset: OfflineSlice["early_warning"] }) {
  const { lead_seconds: lead } = onset;
  return (
    <section className="panel model-panel">
      <div className="panel-title"><ChartLine size={20} aria-hidden="true" /><h2>Появление нового эпизода</h2></div>
      <Facts rows={[
        ["Горизонт после решения", `${number(onset.horizon_seconds)} с`],
        ["Эпизоды с предупреждением до начала", `${onset.episodes_warned_before_start} / ${onset.episodes} · ${percent(onset.fraction_warned_before_start)}`],
        ["Эпизоды с оцениваемой возможностью предупреждения", number(onset.episodes_with_evaluable_opportunity)],
        ["Медиана упреждения, с", number(lead?.median)],
        ["Диапазон упреждения, с", lead ? `${number(lead.min)}–${number(lead.max)}` : "—"],
        ["Ложные предупреждения (окна)", number(onset.false_warning_windows)],
        ["Предупреждения с неизвестным исходом", number(onset.censored_warning_windows)],
        ["Оцениваемое время с известным исходом, ч", number(onset.known_outcome_source_hours)],
        ["Ложные предупреждения за этот час", number(onset.false_warnings_per_evaluable_source_hour)],
        ["Время с отрицательным исходом, ч", number(onset.negative_outcome_source_hours)],
        ["Ложные предупреждения за час отрицательных исходов", number(onset.false_warnings_per_negative_source_hour)],
      ]} />
      <p className="quiet report-paragraph">Каждая выдача в пятисекундном окне считается отдельно. Выдачи с неизвестным исходом исключены из частоты.</p>
    </section>
  );
}

export function OfflineView({ report, inventory }: { report: OfflineReport; inventory?: OfflineInventory }) {
  const [scope, setScope] = useState<"test" | "holdout_test">("test");
  const [task, setTask] = useState<"detector" | "continuation" | "onset">("detector");
  const slice = report[scope];
  return (
    <div className="validation-view">
      <section className="panel model-panel validation-scope">
        <label className="dataset-select">
          Срез оценки
          <select value={scope} onChange={(event) => setScope(event.target.value === "test" ? "test" : "holdout_test")}>
            <option value="test">Весь тест</option>
            <option value="holdout_test">Полностью отложенные семейства</option>
          </select>
        </label>
        <div className="quiet">
          <p>Группы: {number(slice.groups)} · Окна: {number(slice.windows)} · Seed: {formatNumber(report.seed)}</p>
          <p>Семейства вне разработки: {report.holdout_families.join(", ")}.</p>
        </div>
      </section>
      <nav className="view-switch model-switch validation-switch" aria-label="Задача эксперимента">
        <button type="button" aria-pressed={task === "detector"} onClick={() => setTask("detector")}>Детектор</button>
        <button type="button" aria-pressed={task === "continuation"} onClick={() => setTask("continuation")}>Продолжение</button>
        <button type="button" aria-pressed={task === "onset"} onClick={() => setTask("onset")}>Новое начало</button>
      </nav>
      {task === "detector" ? <OfflineDetector detector={slice.detector} threshold={report.thresholds.count_threshold} />
        : task === "continuation" ? <OfflineContinuation continuation={slice.continuation} />
        : <OfflineOnset onset={slice.early_warning} />}
      <section className="panel model-panel">
        <div className="panel-title"><Database size={20} aria-hidden="true" /><h2>Состав выборки</h2></div>
        {inventory ? (
          <>
            <ComparisonTable label="Разбиение по группам" columns={["Обучение", "Настройка", "Тест"]} rows={[
              ["Группы", (["train", "validation", "test"] as const).map((part) => number(inventory.partitions[part].groups))],
              ["Окна", (["train", "validation", "test"] as const).map((part) => number(inventory.partitions[part].windows))],
              ["Положительные эпизоды", (["train", "validation", "test"] as const).map((part) => number(inventory.partitions[part].positive_episodes))],
            ]} />
            <details className="model-details">
              <summary>Прогоны, группы и семейства</summary>
              {(["train", "validation", "test"] as const).map((part) => (
                <div key={part}>
                  <h3>{{ train: "Обучение", validation: "Настройка", test: "Тест" }[part]}</h3>
                  <ul className="report-reasons quiet">{inventory.partitions[part].runs.map((run) => (
                    <li key={run.run_id}>{run.run_id} · {run.group} · {run.family}</li>
                  ))}</ul>
                </div>
              ))}
            </details>
          </>
        ) : <p className="quiet report-paragraph">Инвентарь обучения и настройки доступен в составном отчёте.</p>}
      </section>
    </div>
  );
}
