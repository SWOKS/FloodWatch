import { CheckCircle, CircleHalf, Clock, Question, Shield, WarningCircle } from "@phosphor-icons/react";
import type { AnalyticsStatus, ReplayWindow } from "../shared/api";
import { coverageLabel, decisionLabel, formatNumber, formatTime } from "../shared/format";

interface Props {
  frame?: ReplayWindow;
  sourceId: string;
  threshold: number;
  analytics?: AnalyticsStatus;
}

const reasons: Record<string, string> = {
  recording_started_inside_window: "Запись началась внутри окна.",
  missing_observations: "Журнал наблюдений недоступен.",
  no_reader_checks_in_window: "В окне нет отметок о проверке чтения.",
  read_errors_in_window: "При чтении журнала были ошибки.",
  last_read_failed: "Последняя проверка чтения завершилась ошибкой.",
  last_read_stale: "Последняя проверка чтения устарела.",
  unparsed_log_lines_seen: "В журнале есть неразобранные строки.",
  end_to_end_log_coverage_unconfirmed: "Для этого прогона не подтверждён профиль сбора.",
  window_not_bracketed_by_received_probes: "К моменту решения нет двух контрольных отметок по краям окна.",
  profile_not_verified_before_window: "К началу окна профиль сбора ещё не был подтверждён.",
  log_probe_failed_between_fences: "Одна из контрольных проверок журнала не прошла.",
  read_gap_or_incomplete_line: "При чтении обнаружен разрыв или неполная строка журнала.",
};

export function WindowDetails({ frame, sourceId, threshold, analytics }: Props) {
  const source = frame?.sources.find((row) => row.server_id === sourceId);
  const decision = source?.decision;
  const coverage = source?.coverage;
  const DecisionIcon = decision === "alert" ? WarningCircle : decision === "normal" ? CheckCircle : Question;
  const CoverageIcon = coverage === "complete" ? CheckCircle : coverage === "partial" ? CircleHalf : Question;
  const assessment = source?.analytics;
  const forecast = assessment?.forecast;
  const mode = analytics?.detector_mode ?? assessment?.detector_mode;
  const modelVersion = assessment?.model_version ?? analytics?.model_version;
  const cutoff = assessment?.detector_cutoff ?? analytics?.detector_cutoff;
  const modelReason = assessment?.detector_reason ?? analytics?.detector_reason;
  const reason = source?.issues.map((issue) => reasons[issue]).find(Boolean);

  return (
    <section className="panel detail-panel" aria-labelledby="detail-title">
      <div className="panel-heading">
        <div className="panel-title">
          <Shield aria-hidden="true" size={19} />
          <h2 id="detail-title">Решение детектора</h2>
        </div>
      </div>
      <div className="decision-section" aria-live="polite">
        <p className="method-label quiet">Базовый метод · Пороговое правило</p>
        <div className={`decision-value decision-${decision ?? "idle"}`} data-decision={decision}>
          <DecisionIcon aria-hidden="true" size={23} weight="bold" />
          <strong>{decision ? decisionLabel[decision] : "Ожидание окна"}</strong>
        </div>
        <p className="rule-copy quiet">Порог тревоги по числу запросов за 5 с: <b className="mono">{formatNumber(threshold)}</b></p>
      </div>

      <div className="coverage-section analytical-status" aria-live="polite">
        {mode && mode !== "unavailable" && (
          <>
            <p className="method-label quiet">{mode === "alerts" ? "Модель создаёт тревоги" : "Модель · Режим сравнения"}</p>
            <p className="rule-copy" data-model-decision={assessment?.decision}>
              <b>{assessment ? decisionLabel[assessment.decision] : "Ожидание окна"}</b>
            </p>
            <p className="rule-copy quiet detector-version">
              {assessment?.detector_method ?? analytics?.detector_method}
              {modelVersion && <> · <span title={modelVersion}>Версия {modelVersion.slice(0, 12)}</span></>}
            </p>
            {cutoff != null && <p className="rule-copy quiet">
              Оценка: <b className="mono">{assessment?.detector_score == null ? "—" : formatNumber(assessment.detector_score)}</b>
              {" · "}Порог модели: <b className="mono">{formatNumber(cutoff)}</b>
            </p>}
          </>
        )}
        {modelReason && <p className="rule-copy quiet">{modelReason}</p>}
        {!mode && analytics?.model_version && (
          <p className="rule-copy quiet">
            {analytics.detector_method} · <b>{assessment ? decisionLabel[assessment.decision] : "Ожидание окна"}</b>
          </p>
        )}
        <p className="rule-copy quiet" data-forecast-status>
          <b>{assessment?.forecast_status ?? analytics?.forecast_status ?? "Статус прогноза недоступен"}</b>
        </p>
        {forecast ? (
          <p className="rule-copy quiet">
            {forecast.expected ? "Ожидается активность" : "Активность не ожидается"} ·
            {" "}[{formatTime(forecast.window_start)}, {formatTime(forecast.window_end)}) UTC
          </p>
        ) : analytics?.reason && <p className="rule-copy quiet">{analytics.reason}</p>}
      </div>

      <div className="coverage-section">
        <div className="split">
          <span className="quiet">Полнота журнала</span>
          <strong className="coverage-badge" data-coverage={coverage}>
            <CoverageIcon aria-hidden="true" size={16} />
            {coverage ? coverageLabel[coverage] : "Ожидание"}
          </strong>
        </div>
        <p className="coverage-note quiet">
          {coverage === "complete" ? "Запись окна подтверждена к моменту решения."
            : coverage ? reason ?? "К моменту решения полнота записи не подтверждена."
            : "Откройте окно, чтобы увидеть состояние записи."}
        </p>
      </div>

      <dl className="window-times">
        <div className="split">
          <dt>Интервал</dt>
          <dd className="mono">{frame ? `[${formatTime(frame.window_start)}, ${formatTime(frame.window_end)})` : "···"}</dd>
        </div>
        <div className="split">
          <dt><Clock aria-hidden="true" size={15} /> Решение</dt>
          <dd className="mono">{frame ? `${formatTime(frame.decision_at)} UTC` : "···"}</dd>
        </div>
        {frame && (
          <div className="split">
            <dt>Задержка решения</dt>
            <dd className="mono">{formatNumber(frame.decision_delay_seconds)} с</dd>
          </div>
        )}
      </dl>
    </section>
  );
}
