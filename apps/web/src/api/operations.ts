import { request } from './benchmarks';
import {
  defaultOperation,
  workers,
  type ProcessingOperation,
  type WorkerCount,
} from './contracts';
import {
  array,
  boolean,
  integer,
  invalid,
  nullable,
  object,
  parseProcessingOperation,
  string,
  timestamp,
} from './decode';

export const eventWindow = 256;
const retainedOperationLimit = 8;
const phases = ['queued', 'preparing', 'calibration', 'execution'] as const;
const terminalStates = [
  'COMPLETED',
  'FAILED',
  'CANCELLED',
  'UNCONFIRMED',
] as const;
const poolStates = ['RUNNING', ...terminalStates] as const;
const runStates = ['QUEUED', ...poolStates] as const;

/** Validate the bounded headers for runs that can be attached to in the monitor. */
export function parseRetainedOperations(value: unknown) {
  if (!Array.isArray(value) || value.length > retainedOperationLimit)
    throw invalid();
  const runs = array(value, (entry) => {
    const run = object(entry);
    return {
      run_id: id(run.run_id),
      dataset_id: nullable(run.dataset_id, string),
      mode: choice(run.mode, operationModes),
      state: choice(run.state, runStates),
      admitted_at: timestamp(run.admitted_at),
    };
  });
  if (new Set(runs.map((run) => run.run_id)).size !== runs.length)
    throw invalid();
  return runs;
}

/** Retrieve one uncached snapshot catalog without polling or starting work. */
export function getRetainedOperations(signal: AbortSignal) {
  return request('/api/operations', parseRetainedOperations, signal, {
    cache: 'no-store',
  });
}

/**
 * Require a string from the vocabulary supported at this protocol boundary.
 *
 * @param value - Raw value or current selection supplied to this operation.
 * @param choices - Allowed values accepted by the decoder.
 * @throws Error if the response contains unsupported or inconsistent evidence.
 */
function choice<T>(value: unknown, choices: readonly T[]): T {
  const match = choices.find((option) => option === value);
  if (match === undefined) throw invalid();
  return match;
}

/**
 * Recognize the operation identifier format accepted in routes.
 *
 * @param value - Raw value or current selection supplied to this operation.
 * @returns Whether the stated predicate holds for the supplied values.
 */
export function isRunId(value: string): boolean {
  return /^[\da-f]{8}(?:-[\da-f]{4}){3}-[\da-f]{12}$/iu.test(value);
}

/**
 * Require an operational identifier before using it for recovery or polling.
 *
 * @param value - Raw value or current selection supplied to this operation.
 * @throws Error if the response contains unsupported or inconsistent evidence.
 */
function id(value: unknown) {
  const result = string(value);
  if (!isRunId(result)) throw invalid();
  return result;
}

/**
 * Validate the worker instance identifier independently of its numeric PID.
 *
 * @param value - Raw value or current selection supplied to this operation.
 * @throws Error if the response contains unsupported or inconsistent evidence.
 */
function instance(value: unknown) {
  const result = string(value);
  if (!/^[\da-f]{32}$/u.test(result)) throw invalid();
  return result;
}

/**
 * Decode a reported process exit code without inferring its cause.
 *
 * @param value - Raw value or current selection supplied to this operation.
 * @throws Error if the response contains unsupported or inconsistent evidence.
 */
function exitCode(value: unknown) {
  if (typeof value !== 'number' || !Number.isSafeInteger(value))
    throw invalid();
  return value;
}

/**
 * Decode a nonnegative operational progress count.
 *
 * @param value - Raw value or current selection supplied to this operation.
 * @throws Error if the response contains unsupported or inconsistent evidence.
 */
function count(value: unknown) {
  const result = integer(value);
  if (!Number.isSafeInteger(result)) throw invalid();
  return result;
}

/**
 * Decode a positive integer for values that cannot be zero.
 *
 * @param value - Raw value or current selection supplied to this operation.
 * @throws Error if the response contains unsupported or inconsistent evidence.
 */
function positive(value: unknown) {
  const result = count(value);
  if (result === 0) throw invalid();
  return result;
}

/**
 * Validate the worker capacity value used by the fixed execution modes.
 *
 * @param value - Raw value or current selection supplied to this operation.
 */
function capacity(value: unknown) {
  return choice(value, workers);
}

/**
 * Validate the accounting totals in one run or pool snapshot.
 *
 * @param value - Raw value or current selection supplied to this operation.
 * @throws Error if the response contains unsupported or inconsistent evidence.
 */
function progress(value: unknown) {
  const data = object(value);
  const total = count(data.total);
  const outcomes = {
    pending: count(data.pending),
    succeeded: count(data.succeeded),
    failed: count(data.failed),
    unknown: count(data.unknown),
    not_started: count(data.not_started),
  };
  if (Object.values(outcomes).reduce((sum, item) => sum + item, 0) !== total)
    throw invalid();
  return { total, ...outcomes };
}

/**
 * Decode a retained worker observation and optional exit evidence.
 *
 * @param value - Raw value or current selection supplied to this operation.
 */
function worker(value: unknown) {
  const data = object(value);
  const state = choice(data.state, [
    'OBSERVED',
    'STARTED',
    'READY',
    'EXITED',
  ] as const);
  return {
    instance_id: instance(data.instance_id),
    pid: positive(data.pid),
    state,
    exit_code: state === 'EXITED' ? exitCode(data.exit_code) : null,
  };
}

/**
 * Read the calibration trial identity retained in a pool snapshot.
 *
 * @param value - Raw value or current selection supplied to this operation.
 */
function trialScope(value: unknown) {
  const data = object(value);
  return { index: count(data.index), repetition: count(data.repetition) };
}

/**
 * Decode one bounded worker pool snapshot and its progress.
 *
 * @param value - Raw value or current selection supplied to this operation.
 * @throws Error if the response contains unsupported or inconsistent evidence.
 */
function pool(value: unknown) {
  const data = object(value);
  const requested = capacity(data.requested_workers);
  const observed = data.observed_workers;
  if (!Array.isArray(observed) || observed.length > requested) throw invalid();
  const instances = array(observed, worker);
  if (
    new Set(instances.map((entry) => entry.instance_id)).size !==
    instances.length
  )
    throw invalid();
  return {
    execution_id: id(data.execution_id),
    requested_workers: requested,
    trial: nullable(data.trial, trialScope),
    state: choice(data.state, poolStates),
    progress: progress(data.progress),
    observed_workers: instances,
  };
}

/**
 * Decode the recorded adaptive decision and optional supporting estimate.
 *
 * @param value - Raw value or current selection supplied to this operation.
 * @throws Error if the response contains unsupported or inconsistent evidence.
 */
function selection(value: unknown) {
  const data = object(value);
  const status = choice(data.status, ['SELECTED', 'INCONCLUSIVE'] as const);
  const fallback = boolean(data.fallback);
  if (fallback !== (status === 'INCONCLUSIVE')) throw invalid();
  const seconds = data.calibration_seconds;
  if (
    seconds !== undefined &&
    (typeof seconds !== 'number' || !Number.isFinite(seconds) || seconds < 0)
  )
    throw invalid();
  return {
    fallback,
    workers: capacity(data.workers),
    reason: string(data.reason),
    profiled_inputs: count(data.profiled_inputs),
    ...(seconds !== undefined && { calibration_seconds: seconds }),
  };
}

/**
 * Decode optional operational evidence only when the field is present.
 *
 * @param value - Raw value or current selection supplied to this operation.
 * @param parse - Decoder invoked for the supplied wire value.
 */
function optional<T>(value: unknown, parse: (input: unknown) => T): T | null {
  return value === undefined ? null : nullable(value, parse);
}

/**
 * Decode a supported lifecycle event before display.
 *
 * @param value - Raw value or current selection supplied to this operation.
 * @throws Error if the response contains unsupported or inconsistent evidence.
 */
function event(value: unknown) {
  const data = object(value);
  if (data.version !== 1) throw invalid();
  return {
    sequence: positive(data.sequence),
    phase: choice(data.phase, phases),
    type: string(data.type),
    origin: choice(data.origin, ['parent', 'child'] as const),
    execution_id: optional(data.execution_id, id),
    trial_index: optional(data.trial_index, count),
    instance_id: optional(data.instance_id, instance),
    pid: optional(data.pid, positive),
    index: optional(data.index, count),
    exit_code: optional(data.exit_code, exitCode),
  };
}

/**
 * Validate ordered retained events and their snapshot cursor bounds.
 *
 * @param data - Raw input or decoded wire payload to inspect.
 * @param after - Last verified event sequence, or null for the full retained window.
 * @throws Error if the response contains unsupported or inconsistent evidence.
 */
function eventWindowFrom(data: Record<string, unknown>, after: number | null) {
  const last = positive(data.snapshot_sequence);
  const first = positive(data.first_available_sequence);
  const evictions = count(data.event_window_evictions);
  const resync = boolean(data.resync_required);
  const staleCursor = after !== null && (after < first - 1 || after > last);
  const start = after === null || resync ? first : after + 1;
  if (
    first > last ||
    last - first >= eventWindow ||
    evictions !== first - 1 ||
    resync !== staleCursor ||
    !Array.isArray(data.events) ||
    data.events.length !== last - start + 1
  ) {
    throw invalid();
  }
  const events = array(data.events, event);
  if (events.some((entry, index) => entry.sequence !== start + index))
    throw invalid();
  return {
    snapshot_sequence: last,
    first_available_sequence: first,
    event_window_evictions: evictions,
    resync_required: resync,
    events,
  };
}

/** Backend operational execution modes accepted by submission. */
export const operationModes = [
  'manual',
  'adaptive',
  'full-calibration',
  'reuse',
] as const;
export type OperationMode = (typeof operationModes)[number];

/** Common registered dataset input for operational submission. */
interface OperationInput {
  readonly dataset_id: string;
}

/** Output dimensions supplied to fresh Manual or Adaptive execution. */
interface OutputSize {
  readonly width: number;
  readonly height: number;
}

/** Mode-specific API request, with Reuse tied to an existing calibration. */
export type OperationRequest = OperationInput &
  (
    | (OutputSize & {
        readonly mode: 'manual';
        readonly workers: WorkerCount;
        readonly operation?: ProcessingOperation;
      })
    | (OutputSize & { readonly mode: 'adaptive' | 'full-calibration' })
    | { readonly mode: 'reuse'; readonly calibration_id: string }
  );

/**
 * Decode the consumed C2 fields and verify the server's window against this request.
 * @param value - Raw value or current selection supplied to this operation.
 * @param runId - Operational run identifier for admission recovery or monitoring.
 * @param after - Last verified event sequence, or null for the full retained window.
 * @returns Validated operation evidence.
 * @throws Error if the response contains unsupported or inconsistent evidence.
 */
export function parseOperation(
  value: unknown,
  runId: string,
  after: number | null,
) {
  const data = object(value);
  if (data.schema_version !== 1 || data.run_id !== runId) throw invalid();
  const mode = choice(data.mode, operationModes);
  const source = optional(data.source_calibration_id, id);
  if ((mode === 'reuse') !== (source !== null)) throw invalid();
  return {
    run_id: id(data.run_id),
    dataset_id: nullable(data.dataset_id, string),
    mode,
    operation: optional(data.operation, parseProcessingOperation),
    source_calibration_id: source,
    requested_workers: nullable(data.requested_workers, capacity),
    state: choice(data.state, runStates),
    phase: choice(data.phase, phases),
    cancel_requested: boolean(data.cancel_requested),
    error_code: nullable(data.error_code, string),
    progress: progress(data.progress),
    pool: nullable(data.pool, pool),
    selection: nullable(data.selection, selection),
    calibration_trials_finished: count(data.calibration_trials_finished),
    final_execution_id: nullable(data.final_execution_id, id),
    observed_at: timestamp(data.observed_at),
    transport_dropped_lower_bound: count(data.transport_dropped_lower_bound),
    transport_loss_count_unquantified: boolean(
      data.transport_loss_count_unquantified,
    ),
    transport_unavailable: boolean(data.transport_unavailable),
    coverage: choice(data.coverage, [
      'best_effort',
      'best_effort_with_gaps',
      'unavailable',
    ] as const),
    ...eventWindowFrom(data, after),
  };
}

/** Validated run snapshot suitable for live polling and recovery. */
export type OperationSnapshot = ReturnType<typeof parseOperation>;
/** Backend operational lifecycle state as returned in a snapshot. */
export type OperationState = OperationSnapshot['state'];
/** Validated event in the bounded worker observation window. */
export type OperationEvent = ReturnType<typeof event>;
/** Validated accounting totals for a live operation. */
export type OperationProgress = ReturnType<typeof progress>;

/**
 * Check whether the operation has reached a backend terminal state.
 *
 * @param state - Current tracked lifecycle or feature state.
 * @returns Whether the backend considers the operation terminal.
 */
export const isOperationTerminal = (state: OperationSnapshot['state']) =>
  state !== 'QUEUED' && state !== 'RUNNING';

export const operationAdmissionUnavailable = 'coordinator_unavailable';

/**
 * Admit one operation. A missing acceptance response leaves admission uncertain.
 * @param body - Validated request payload for this operation.
 * @param signal - Abort signal owned by the caller or active request.
 */
export function startOperation(body: OperationRequest, signal: AbortSignal) {
  return request(
    '/api/operations',
    (value) => {
      const snapshot = parseOperation(value, id(object(value).run_id), null);
      if (
        snapshot.dataset_id !== body.dataset_id ||
        snapshot.mode !== body.mode
      )
        throw invalid();
      if (
        body.mode === 'manual' &&
        (snapshot.requested_workers !== body.workers ||
          (snapshot.operation !== null &&
            snapshot.operation !== (body.operation ?? defaultOperation)))
      )
        throw invalid();
      if (
        body.mode === 'reuse' &&
        snapshot.source_calibration_id !== body.calibration_id
      )
        throw invalid();
      return snapshot;
    },
    signal,
    {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(body),
    },
    operationAdmissionUnavailable,
  );
}

/**
 * Request cooperative cancellation and read the observed state after acceptance.
 *
 * @param runId - Operational run identifier for admission recovery or monitoring.
 * @param signal - Abort signal owned by the caller or active request.
 */
export function cancelOperation(runId: string, signal: AbortSignal) {
  return request(
    `/api/operations/${encodeURIComponent(runId)}/cancel`,
    (body) => {
      const snapshot = parseOperation(body, runId, null);
      if (!snapshot.cancel_requested && !isOperationTerminal(snapshot.state))
        throw invalid();
      return snapshot;
    },
    signal,
    { method: 'POST' },
  );
}

/**
 * Fetch the current snapshot and event suffix since the optional cursor.
 *
 * @param runId - Operational run identifier for admission recovery or monitoring.
 * @param after - Last verified event sequence, or null for the full retained window.
 * @param signal - Abort signal owned by the caller or active request.
 */
export function getOperation(
  runId: string,
  after: number | null,
  signal: AbortSignal,
) {
  const query = after === null ? '' : `?after=${after}`;
  return request(
    `/api/operations/${encodeURIComponent(runId)}${query}`,
    (body) => parseOperation(body, runId, after),
    signal,
    { cache: 'no-store' },
  );
}

/**
 * Read the server's shareable projection, keeping it intact for download.
 * @param runId - Operational run identifier for admission recovery or monitoring.
 * @param signal - Abort signal owned by the caller or active request.
 */
export function getOperationDiagnostics(runId: string, signal: AbortSignal) {
  return request(
    `/api/operations/${encodeURIComponent(runId)}/diagnostics`,
    (body) => {
      const summary = object(body);
      if (
        summary.schema_version !== 1 ||
        summary.mode !== 'worker-failure-diagnostics-v1' ||
        summary.source !== 'live_snapshot'
      )
        throw invalid();
      optional(summary.operation, parseProcessingOperation);
      return summary;
    },
    signal,
    { cache: 'no-store' },
  );
}
