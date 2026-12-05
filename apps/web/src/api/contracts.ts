export const workers = [1, 2, 4, 8] as const;
/** Worker counts supported by fixed comparisons and manual execution. */
export type WorkerCount = (typeof workers)[number];
export const maxCustomWorkerCount = 16;
export const maxCustomConfigurations = 10;
export const defaultOperation = 'resize-grayscale-v1';
/** Processing identities supported by the standalone API. */
export const operationLabels = {
  'resize-grayscale-v1': 'Resize + Grayscale',
  'resize-rgb-v1': 'Resize + RGB',
  'resize-gaussian-blur-v1': 'Resize + Gaussian Blur',
  'resize-edge-detection-v1': 'Resize + Edge Detection',
} as const;
export type ProcessingOperation = keyof typeof operationLabels;
/** Backend benchmark lifecycle states transported to the dashboard. */
export type JobState =
  'QUEUED' | 'RUNNING' | 'COMPLETED' | 'FAILED' | 'CANCELLED';
/** Benchmark submission options, including the requested pool sizes and optional sequential baseline. */
export interface RunRequest {
  dataset_id: string;
  operation: ProcessingOperation;
  width: number;
  height: number;
  repetitions: number;
  seed: number;
  sampling_interval: number;
  tiny: boolean;
  worker_counts?: readonly number[];
  include_sequential?: boolean;
}
/** Registered dataset metadata or an entry carrying a discovery error. */
export interface Dataset {
  display_name?: string | null;
  source?: string;
  selection_mode?: string | null;
  excluded_count?: number;
  dataset_id: string;
  input_count: number | null;
  total_bytes: number | null;
  manifest_sha256: string | null;
  error_code: string | null;
}
/** Durable benchmark state with acknowledged work counts and a stable identifier. */
export interface Job {
  id: string;
  request: RunRequest;
  manifest_sha256: string;
  input_count: number;
  state: JobState;
  created_at: string;
  started_at: string | null;
  ended_at: string | null;
  cancel_requested: boolean;
  completed_batches: number;
  total_batches: number;
  succeeded_images: number;
  failed_images: number;
  unknown_batches: number;
  error_code: string | null;
}
/** Measured batch duration distribution with unavailable values represented explicitly. */
export interface Distribution {
  count: number;
  mean: number | null;
  median: number | null;
  minimum: number | null;
  maximum: number | null;
  sample_stddev: number | null;
}
/** Server-computed summary for one execution configuration. */
export interface WorkerSummary {
  workers: number;
  measured_count: number;
  complete: boolean;
  elapsed: Distribution | null;
  mean_throughput: number | null;
  speedup: number | null;
  efficiency_percent: number | null;
  cpu_mean_core_percent: number | null;
  rss_peak_mib: number | null;
  cpu_runs_available: number;
  memory_runs_available: number;
}
/** Run-level decoded-output coverage included in a sequential comparison. */
export interface VerificationRecord {
  workers: number;
  repetition: number;
  parity: {
    verified: number;
    issues: readonly { index: number; code: string }[];
    unexpected_output: boolean;
  } | null;
}
/** Validated benchmark evidence, comparison baseline, and configuration summaries. */
export interface Metrics {
  schema_version: 1 | 2 | 3;
  speedup_baseline?: 'sequential';
  context_id: string;
  summaries: WorkerSummary[];
  experiment: {
    experiment_id?: string;
    status: string;
    verification?: VerificationRecord[];
    context: {
      tiny: boolean;
      environment: {
        cpu_model: string | null;
        logical_cpus: number | null;
        os_name: string;
        python_version: string;
      };
    };
  };
}
/** Retained job and available summary for the history list. */
export interface HistoryItem {
  job: Job;
  summaries: WorkerSummary[] | null;
}
/** Retained job and any detailed benchmark evidence. */
export interface HistoryDetail {
  job: Job;
  result: Metrics | null;
}
/**
 * Check whether the benchmark status can no longer make progress.
 *
 * @param state - Current tracked lifecycle or feature state.
 * @returns Whether the job is in a terminal state.
 */
export const isTerminal = (state: JobState) =>
  state !== 'QUEUED' && state !== 'RUNNING';
