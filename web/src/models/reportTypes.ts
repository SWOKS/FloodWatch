import type { Decision } from "../shared/api";

export type TrafficKind = "background" | "legitimate_surge" | "http_flood";

export interface ReportPoint {
  run_id: string;
  server_id: string;
  window_start: string;
  window_end: string;
  decision_at?: string;
  features?: Record<string, number>;
  request_count: number;
  unique_ips: number;
  traffic: TrafficKind;
  baseline: Decision;
  logistic: Decision | null;
}

export interface Episode {
  run_id: string;
  server_id: string;
  started_at: string;
  duration_seconds: number;
  delay_seconds: number | null;
}

export interface DetectorMetrics {
  available_windows: number;
  compared_windows: number;
  decision_coverage: number | null;
  precision: number | null;
  recall: number | null;
  episode_count: number;
  detected_episodes: number;
  missed_episodes: number;
  long_episode_count: number;
  long_detected_within_10_seconds: number;
  episodes: Episode[];
  false_alert_episodes: number;
  normal_exposure_source_hours: number;
  false_alerts_per_normal_source_hour: number | null;
  legitimate_surge_comparable_windows: number;
  false_alert_legitimate_surge_episodes: number;
}

interface DetectorComparison {
  count_threshold: DetectorMetrics;
  logistic: DetectorMetrics | null;
}

interface Split {
  groups: number;
  windows: number;
  positive_episodes: number;
  normal_comparable_hours: number;
  group_ids: string[];
  run_ids: string[];
}
export interface Experiment {
  provenance: "recorded" | "synthetic_test";
  status: string;
  reasons: string[];
  model_version?: string;
  baseline_threshold: number;
  splits: Record<"train" | "validation" | "test", Split>;
  comparable_normal_only_test_hours: number;
  normal_only_test_hours: number;
  independent_quality_confirmed: boolean;
  map_points: ReportPoint[];
  map_window_count: number;
  detector: DetectorComparison | null;
  normal_only_test_detector: DetectorComparison | null;
  forecast: {
    status: "admitted" | "blocked";
    reasons: string[];
    common_target_windows: number;
    positive_targets: number;
    negative_targets: number;
    brier: { model: number | null; persistence: number | null; development_frequency: number | null };
  };
  early_warning: { status: string; reason: string; horizon_seconds: number };
}

export interface FrozenReport {
  schema: "floodwatch_model_report_v1";
  version: string;
  recorded: Experiment | null;
  synthetic: Experiment | null;
}

export interface OfflineSlice {
  groups: number;
  windows: number;
  detector: {
    count_threshold: DetectorMetrics;
    logistic: DetectorMetrics;
    boosting?: DetectorMetrics;
  };
  continuation: {
    common_target_windows: number;
    detector_alert_windows: number;
    positive_targets: number;
    negative_targets: number;
    brier: Experiment["forecast"]["brier"];
  };
  early_warning: {
    horizon_seconds: number;
    episodes: number;
    episodes_with_evaluable_opportunity: number;
    episodes_warned_before_start: number;
    fraction_warned_before_start: number | null;
    lead_seconds: { min: number; median: number; max: number } | null;
    false_warning_windows: number;
    censored_warning_windows: number;
    known_outcome_source_hours: number;
    negative_outcome_source_hours: number;
    false_warnings_per_evaluable_source_hour: number | null;
    false_warnings_per_negative_source_hour: number | null;
  };
}

export interface OfflineReport {
  schema: "floodwatch_offline_report_v1";
  model_version: string;
  seed: number;
  thresholds: { count_threshold: number };
  holdout_families: string[];
  test: OfflineSlice;
  holdout_test: OfflineSlice;
}

export interface OfflineInventory {
  partitions: Record<"train" | "validation" | "test", {
    groups: number;
    windows: number;
    positive_episodes: number;
    runs: { run_id: string; family: string; group: string }[];
  }>;
}

interface PilotProfile {
  profile: string;
  run_id: string;
  duration_seconds: number;
  verified_requests: number;
  observed_windows: number;
  coverage: { complete?: number; partial?: number; unknown?: number };
  missing_request_count_windows: number;
  labelled_comparable_windows: number;
  comparable_exposure_hours: number;
  classes: { confirmed_zero: number; nonzero_background: number; legitimate_surge: number };
  minimum_requests: number;
  maximum_requests: number;
  at_or_above_threshold_by_coverage: Record<string, number>;
  false_alert_windows: number;
  false_alert_series: number;
  false_alert_series_per_hour: number | null;
}

export interface PilotReport {
  group: string;
  threshold: number;
  profiles: PilotProfile[];
  example: {
    run_id: string;
    server_id: string;
    window_start: string;
    window_end: string;
    decision_at: string;
    features: Record<string, number>;
    label: "legitimate_surge";
    threshold_decision: "alert";
  };
}

export interface ValidationReport {
  schema: "floodwatch_model_report_v2";
  version: string;
  legacy: FrozenReport;
  offline: OfflineReport;
  inventory: OfflineInventory;
  pilot: PilotReport;
}

export type PublishedReport = FrozenReport | OfflineReport | ValidationReport;
export type ModelReportResponse = PublishedReport | { status: "unavailable"; reason: string };
