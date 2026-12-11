import type { DetectorComparisonReport } from "../models/DetectorComparison";
import type { ModelReportResponse } from "../models/reportTypes";

export type Coverage = "complete" | "partial" | "unknown";
export type Decision = "alert" | "normal" | "unavailable";

export interface Run {
  run_id: string;
  origin: string;
  started_at: string;
  ended_at: string;
  source_ids: string[];
}

export interface Catalog {
  runs: Run[];
  threshold: number;
  rule_version: string;
}

export interface RunDetail extends Run {
  window_count: number;
}

export interface AnalyticsStatus {
  detector_method: string;
  model_version: string | null;
  detector_mode?: "comparison" | "alerts" | "unavailable";
  detector_cutoff?: number;
  detector_reason?: string | null;
  forecast_admitted: boolean;
  forecast_status: string;
  reason: string | null;
}

export interface AnalyticalAssessment {
  model_version: string;
  detector_method: string;
  detector_score: number | null;
  detector_mode?: "comparison" | "alerts";
  detector_cutoff?: number;
  detector_reason?: string | null;
  decision: Decision;
  forecast_status: string;
  forecast: { window_start: string; window_end: string; score?: number; expected: boolean } | null;
}

export interface AnalyticalAlert {
  server_id: string;
  decision_at: string;
  model_version: string;
}

export interface SourceWindow {
  server_id: string;
  request_count: number | null;
  coverage: Coverage;
  decision: Decision;
  issues: string[];
  late_lines_received: number;
  analytics?: AnalyticalAssessment;
}

export interface ReplayWindow {
  run_id: string;
  step: number;
  window_start: string;
  window_end: string;
  decision_at: string;
  decision_delay_seconds: number;
  sources: SourceWindow[];
  threshold: number;
  rule_version: string;
}

export interface LiveStatus {
  available: boolean;
  state: "idle" | "running" | "complete" | "failed";
  run_id: string | null;
  started_at: string | null;
  ended_at: string | null;
  windows: ReplayWindow[];
  error: string | null;
}

export interface Alert {
  server_id: string;
  window_start: string;
  window_end: string;
  decision_at: string;
  rule_version: string;
  threshold: number;
  request_count: number;
}

async function getJson<T>(path: string, signal: AbortSignal, method = "GET"): Promise<T> {
  let response: Response;
  try {
    response = await fetch("/api/v1" + path, { signal, method });
  } catch (error) {
    if (signal.aborted) throw error;
    throw new Error("Нет связи с API FloodWatch.");
  }
  if (!response.ok) {
    const body = await response.json().catch(() => null);
    throw new Error(typeof body?.detail === "string" ? body.detail : "API вернул ошибку.");
  }
  return response.json() as Promise<T>;
}

function runPath(runId: string) {
  return "/runs/" + encodeURIComponent(runId);
}

export const api = {
  detectorComparison: (signal: AbortSignal) =>
    getJson<DetectorComparisonReport | { status: "unavailable"; reason: string }>("/detector-comparison", signal),
  modelReport: (signal: AbortSignal) => getJson<ModelReportResponse>("/model-report", signal),
  live: (signal: AbortSignal) => getJson<LiveStatus>("/live", signal),
  liveStart: (signal: AbortSignal) => getJson<LiveStatus>("/live/start", signal, "POST"),
  liveStop: (runId: string, signal: AbortSignal) =>
    getJson<LiveStatus>("/live/stop?run_id=" + encodeURIComponent(runId), signal, "POST"),
  analyticsStatus: (signal: AbortSignal) => getJson<AnalyticsStatus>("/analytics", signal),
  catalog: (signal: AbortSignal) => getJson<Catalog>("/runs", signal),
  health: (signal: AbortSignal) => getJson<{ status: string }>("/health", signal),
  detail: (runId: string, signal: AbortSignal) => getJson<RunDetail>(runPath(runId), signal),
  window: (runId: string, step: number, signal: AbortSignal) =>
    getJson<ReplayWindow>(runPath(runId) + "/windows/" + step, signal, "POST"),
  analyticalAlerts: (runId: string, signal: AbortSignal) =>
    getJson<{ alerts: AnalyticalAlert[] }>(runPath(runId) + "/analytics/alerts", signal),
  alerts: (runId: string, signal: AbortSignal) =>
    getJson<{ alerts: Alert[] }>(runPath(runId) + "/alerts", signal),
};
