import { useEffect, useState } from "react";
import { ArrowLeft, ArrowRight, ChartLine, Clock, Database, ListChecks, Pulse, Shield } from "@phosphor-icons/react";
import { api } from "../shared/api";
import { formatNumber, formatTime, message } from "../shared/format";
import type { DetectorMetrics, Experiment, PublishedReport } from "./reportTypes";
import { OfflineContinuation, OfflineOnset, OfflineView, PilotView } from "./ValidationReport";
import { WindowMap } from "./WindowMap";
import { DetectorComparison, type DetectorComparisonReport } from "./DetectorComparison";

type Tab = "detector" | "forecast";
type Dataset = "recorded" | "synthetic" | "pilot" | "offline";
const fractions = new Intl.NumberFormat("ru-RU", { style: "percent", maximumFractionDigits: 1 });
const decimals = new Intl.NumberFormat("ru-RU", { maximumFractionDigits: 3 });

const value = (number?: number | null) => number == null ? "—" : formatNumber(number);
const decimal = (number?: number | null) => number == null ? "—" : decimals.format(number);
const percent = (number?: number | null) => number == null ? "—" : fractions.format(number);

function DetectorReport({ report }: { report: Experiment }) {
  const detector = report.detector;
  const normal = report.normal_only_test_detector;
  const comparisons: [string, (metrics: DetectorMetrics) => string][] = [
    ["Сравнимые окна", (metrics) => value(metrics.compared_windows)],
    ["Доля окон с доступной оценкой", (metrics) => percent(metrics.decision_coverage)],
    ["Найдено эпизодов", (metrics) => value(metrics.detected_episodes)],
    ["Пропущено эпизодов", (metrics) => value(metrics.missed_episodes)],
    ["Эпизоды от 15 с, обнаруженные за первые 10 с", (metrics) => `${metrics.long_detected_within_10_seconds} / ${metrics.long_episode_count}`],
    ["Доля верных тревог по окнам (precision)", (metrics) => percent(metrics.precision)],
    ["Доля обнаруженных окон Flood (recall)", (metrics) => percent(metrics.recall)],
  ];
  const bgMetrics: [string, (metrics: DetectorMetrics) => string][] = [
    ["Фон с доступной оценкой, ч", (metrics) => decimal(metrics.normal_exposure_source_hours)],
    ["Ложные тревоги", (metrics) => value(metrics.false_alert_episodes)],
    ["Ложные тревоги за час", (metrics) => decimal(metrics.false_alerts_per_normal_source_hour)],
    ["Окна легальных всплесков", (metrics) => value(metrics.legitimate_surge_comparable_windows)],
    ["Ложные тревоги на легальных всплесках", (metrics) => value(metrics.false_alert_legitimate_surge_episodes)],
  ];
  const episodes = detector?.logistic?.episodes ?? detector?.count_threshold.episodes ?? [];
  const columns = (name: string, render: (metrics: DetectorMetrics) => string, group: Experiment["detector"]) => (
    <tr key={name}>
      <th scope="row">{name}</th>
      <td className="mono">{group ? render(group.count_threshold) : "—"}</td>
      <td className="mono">{group?.logistic ? render(group.logistic) : "—"}</td>
    </tr>
  );

  return (
    <div className="model-grid">
      <section className="panel model-panel" aria-labelledby="compare-detectors">
        <div className="panel-title">
          <Shield size={20} aria-hidden="true" />
          <h2 id="compare-detectors">Порог и логистическая регрессия</h2>
        </div>
        <p className="quiet report-paragraph">
          {detector ? `Сравнение на тестовой части. Порог по числу запросов за 5 с: ${formatNumber(report.baseline_threshold)}.`
            : "Тестовых окон для сравнения пока нет."}
        </p>
        <table className="report-table">
          <thead><tr><th scope="col">Метрика</th><th scope="col">Порог</th><th scope="col">Логистика</th></tr></thead>
          <tbody>{comparisons.map(([name, render]) => columns(name, render, detector))}</tbody>
        </table>
        <h3>Отдельные прогоны нормального фона</h3>
        <p className="quiet report-paragraph">Размеченный фон, ч: {decimal(report.normal_only_test_hours)}. Фон с доступной оценкой, ч: {decimal(report.comparable_normal_only_test_hours)}.</p>
        <table className="report-table">
          <thead><tr><th scope="col">Метрика</th><th scope="col">Порог</th><th scope="col">Логистика</th></tr></thead>
          <tbody>{bgMetrics.map(([name, render]) => columns(name, render, normal))}</tbody>
        </table>
        {episodes.length > 0 && (
          <details className="model-details">
            <summary>Задержка по эпизодам ({formatNumber(episodes.length)})</summary>
            <ol>
              {episodes.map((episode, index) => (
                <li key={index}>
                  <span>{formatTime(episode.started_at)} UTC · {decimal(episode.duration_seconds)} с</span>
                  <span className="quiet">
                    Порог {detector?.count_threshold.episodes[index]?.delay_seconds == null
                      ? "—" : `${decimal(detector.count_threshold.episodes[index].delay_seconds)} с`}
                    {" · "}Логистика {detector?.logistic?.episodes[index]?.delay_seconds == null
                      ? "—" : `${decimal(detector.logistic.episodes[index].delay_seconds)} с`}
                  </span>
                </li>
              ))}
            </ol>
          </details>
        )}
      </section>
      <WindowMap key={report.provenance} points={report.map_points} total={report.map_window_count} threshold={report.baseline_threshold} />
    </div>
  );
}

function ForecastReport({ report }: { report: Experiment }) {
  const { forecast, early_warning: early } = report;
  return (
    <div className="model-grid">
      <section className="panel model-panel" aria-labelledby="forecast-protocol">
        <div className="panel-title">
          <Clock size={20} aria-hidden="true" />
          <h2 id="forecast-protocol">Продолжение эпизода</h2>
        </div>
        <div className="forecast-timeline" aria-label="История, решение и целевое окно">
          <div><strong>Последняя минута</strong><span>12 полных окон по 5 с</span></div>
          <ArrowRight size={18} aria-hidden="true" />
          <div><strong>Решение</strong><span>В текущем окне есть тревога</span></div>
          <ArrowRight size={18} aria-hidden="true" />
          <div><strong>Целевое окно</strong><span>От +25 до +30 с</span></div>
        </div>
        <p className="quiet report-paragraph">
          Сравнимых тестовых окон: {formatNumber(forecast.common_target_windows)}.
          {" "}Эпизод продолжился: {formatNumber(forecast.positive_targets)}. Продолжения нет: {formatNumber(forecast.negative_targets)}.
        </p>
        <table className="report-table">
          <thead><tr><th scope="col">Метод</th><th scope="col">Brier score ↓</th></tr></thead>
          <tbody>
            <tr><th scope="row">Модель</th><td className="mono">{decimal(forecast.brier.model)}</td></tr>
            <tr><th scope="row">Перенос текущей тревоги</th><td className="mono">{decimal(forecast.brier.persistence)}</td></tr>
            <tr><th scope="row">Постоянная частота из данных разработки</th><td className="mono">{decimal(forecast.brier.development_frequency)}</td></tr>
          </tbody>
        </table>
        <h3 data-report-forecast={forecast.status}>{forecast.status === "admitted" ? "Прогноз допущен" : "Прогноз не допущен"}</h3>
        {forecast.reasons.length > 0 && (
          <ul className="report-reasons quiet">{forecast.reasons.map((item) => <li key={item}>{item}</li>)}</ul>
        )}
      </section>
      <section className="panel model-panel" aria-labelledby="early-warning">
        <div className="panel-title">
          <ChartLine size={20} aria-hidden="true" />
          <h2 id="early-warning">До начала нового эпизода</h2>
        </div>
        <dl className="report-facts">
          <div><dt>Горизонт</dt><dd>{early.horizon_seconds} с</dd></div>
          <div><dt>Статус</dt><dd>{early.status === "not_evaluated" ? "Отдельный тест не проводился" : early.status}</dd></div>
        </dl>
        <p className="quiet report-paragraph">{early.reason}</p>
        <p className="quiet report-paragraph">На размеченном тесте измерим долю эпизодов с предупреждением до начала, время упреждения и число ложных предупреждений за час.</p>
      </section>
    </div>
  );
}

function PartitionSummary({ report }: { report: Experiment }) {
  return (
    <details className="panel model-panel model-details partition-summary">
      <summary><Database size={16} aria-hidden="true" /> Разбиение по независимым группам</summary>
      <table className="report-table">
        <thead><tr><th scope="col">Часть</th><th scope="col">Группы</th><th scope="col">Окна</th><th scope="col">Эпизоды</th></tr></thead>
        <tbody>
          {(["train", "validation", "test"] as const).map((part) => {
            const item = report.splits[part];
            return (
              <tr key={part}>
                <th scope="row">{({ train: "Обучение", validation: "Настройка", test: "Тест" })[part]}</th>
                <td className="mono">{value(item.groups)}</td><td className="mono">{value(item.windows)}</td><td className="mono">{value(item.positive_episodes)}</td>
              </tr>
            );
          })}
        </tbody>
      </table>
    </details>
  );
}

export default function ModelReport() {
  const [published, setPublished] = useState<PublishedReport>();
  const [comparison, setComparison] = useState<DetectorComparisonReport>();
  const [comparisonTab, setComparisonTab] = useState<Tab | "previous">("detector");
  const [dataset, setDataset] = useState<Dataset>("recorded");
  const [tab, setTab] = useState<Tab>("detector");
  const [status, setStatus] = useState("Загружаем отчёт…");
  const [failure, setFailure] = useState(false);
  const [retry, setRetry] = useState(0);

  useEffect(() => {
    const controller = new AbortController();
    api.detectorComparison(controller.signal).then((result) => {
      if (!controller.signal.aborted && "schema" in result) setComparison(result);
    }).catch(() => undefined);
    api.modelReport(controller.signal).then((result) => {
      if (controller.signal.aborted) return;
      if ("schema" in result) {
        setPublished(result);
        if (result.schema === "floodwatch_offline_report_v1") {
          setDataset("offline");
          setStatus("");
        } else {
          const legacy = result.schema === "floodwatch_model_report_v2" ? result.legacy : result;
          setDataset(legacy.recorded ? "recorded" : legacy.synthetic ? "synthetic" : "offline");
          setStatus(legacy.recorded || legacy.synthetic || result.schema === "floodwatch_model_report_v2"
            ? "" : "В отчёте нет результатов эксперимента.");
        }
      } else {
        setStatus(result.reason);
      }
    }).catch((error) => {
      if (!controller.signal.aborted) {
        setStatus(message(error));
        setFailure(true);
      }
    });
    return () => controller.abort();
  }, [retry]);

  const combined = published?.schema === "floodwatch_model_report_v2" ? published : undefined;
  const legacy = combined?.legacy ?? (published?.schema === "floodwatch_model_report_v1" ? published : undefined);
  const offline = combined?.offline ?? (published?.schema === "floodwatch_offline_report_v1" ? published : undefined);
  const report = dataset === "recorded" || dataset === "synthetic" ? legacy?.[dataset] : undefined;
  const legacyVersion = published?.schema === "floodwatch_offline_report_v1" ? published.model_version : published?.version;
  const showLegacy = !comparison || comparisonTab === "previous";
  const version = showLegacy ? legacyVersion : comparison.model_version;
  return (
    <>
      <header className="topbar">
        <div className="shell topbar-content">
          <div className="wordmark"><span className="mark"><Pulse size={23} aria-hidden="true" weight="bold" /></span>FloodWatch</div>
          <a className="topbar-link" href="/"><ArrowLeft size={16} aria-hidden="true" />К наблюдению</a>
        </div>
      </header>
      <main className="shell model-report">
        <div className="workspace-heading">
          <div className="heading-copy">
            <h1>Модели и проверка</h1>
            <p className="quiet model-subtitle">Замороженный отчёт эксперимента. Результаты текущего наблюдения остаются в панели.</p>
          </div>
          {version && <span className="report-id mono" title={version}>Версия {version.slice(0, 10)}</span>}
        </div>
        {comparison && (
          <nav className="view-switch model-switch validation-switch" aria-label="Раздел отчёта">
            <button type="button" aria-pressed={comparisonTab === "detector"} onClick={() => setComparisonTab("detector")}>
              <Shield size={16} aria-hidden="true" /> Детектор
            </button>
            <button type="button" aria-pressed={comparisonTab === "forecast"} onClick={() => setComparisonTab("forecast")}>
              <ListChecks size={16} aria-hidden="true" /> Прогнозатор
            </button>
            {published && <button type="button" aria-pressed={comparisonTab === "previous"} onClick={() => setComparisonTab("previous")}>
              Предыдущие отчёты
            </button>}
          </nav>
        )}
        {comparison && comparisonTab === "detector" && <DetectorComparison report={comparison} />}
        {comparison && comparisonTab === "forecast" && (
          offline ? <div className="validation-view">
            <p className="quiet report-paragraph">Результаты предыдущего синтетического эксперимента.</p>
            <OfflineContinuation continuation={offline.test.continuation} />
            <OfflineOnset onset={offline.test.early_warning} />
          </div> : legacy?.recorded || legacy?.synthetic
            ? <ForecastReport report={(legacy.recorded ?? legacy.synthetic)!} />
            : <div className="panel load-panel quiet" role="status">{status || "Отчёт прогнозатора недоступен."}</div>
        )}
        {showLegacy && status && <div className="panel load-panel quiet" role={failure ? "alert" : "status"}>
          {status}
          {failure && <button className="text-button" type="button" onClick={() => {
            setFailure(false);
            setStatus("Загружаем отчёт…");
            setRetry((current) => current + 1);
          }}>Повторить</button>}
        </div>}
        {showLegacy && published && !status && (
          <section className="panel report-context" aria-label="Происхождение данных">
            <div className="report-context-copy">
              {report && <>
                <strong>{dataset === "synthetic" ? "Синтетический эксперимент"
                  : report.independent_quality_confirmed ? "Цели качества на записях подтверждены"
                  : "Качество на независимых записях не подтверждено"}</strong>
                <p className="quiet" data-provenance={report.provenance}>
                  {dataset === "synthetic"
                    ? "Офлайн-проверка подготовки, обучения и оценки. В рабочем режиме модель не используется."
                    : `Тестовый фон с доступным решением: ${decimal(report.comparable_normal_only_test_hours)} ч.`}
                </p>
                {report.model_version && <p className="quiet">Артефакт модели <code title={report.model_version}>{report.model_version.slice(0, 12)}</code></p>}
                {dataset === "recorded" && report.reasons.length > 0 && (
                  <details className="model-details">
                    <summary>Условия проверки</summary>
                    <ul className="report-reasons quiet">{report.reasons.map((item) => <li key={item}>{item}</li>)}</ul>
                  </details>
                )}
              </>}
              {dataset === "pilot" && <>
                <strong>Реальные записи разработки</strong>
                <p className="quiet" data-provenance="recorded">Фон и законные всплески одной кампании. Данные не входят в независимый тест.</p>
              </>}
              {dataset === "offline" && <>
                <strong>Новый офлайн-эксперимент</strong>
                <p className="quiet" data-provenance="synthetic_test">Проверка на синтетических HTTP-фикстурах. Рабочий режим использует пороговое правило.</p>
              </>}
            </div>
            <label className="dataset-select">
              Данные эксперимента
              <select value={dataset} onChange={(event) => setDataset(event.target.value as Dataset)}>
                {legacy?.recorded && <option value="recorded">{combined ? "Реальный длительный фон" : "Записанные прогоны"}</option>}
                {combined && <option value="pilot">Пилот нормального трафика</option>}
                {offline && <option value="offline">Новый офлайн-эксперимент</option>}
                {legacy?.synthetic && <option value="synthetic">{combined ? "Синтетическая проверка v1.1" : "Синтетическая проверка"}</option>}
              </select>
            </label>
          </section>
        )}
        {showLegacy && report && (
          <>
            <nav className="view-switch model-switch" aria-label="Задача эксперимента">
              <button type="button" aria-pressed={tab === "detector"} onClick={() => setTab("detector")}>
                <Shield size={16} aria-hidden="true" /> Детектор
              </button>
              <button type="button" aria-pressed={tab === "forecast"} onClick={() => setTab("forecast")}>
                <ListChecks size={16} aria-hidden="true" /> Прогнозатор
              </button>
            </nav>
            {tab === "detector" ? <DetectorReport report={report} /> : <ForecastReport report={report} />}
            <PartitionSummary report={report} />
          </>
        )}
        {showLegacy && dataset === "pilot" && combined && <PilotView pilot={combined.pilot} />}
        {showLegacy && dataset === "offline" && offline && <OfflineView report={offline} inventory={combined?.inventory} />}
      </main>
    </>
  );
}
