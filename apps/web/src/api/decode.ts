import {
  maxCustomConfigurations,
  maxCustomWorkerCount,
  operationLabels,
  workers,
  type Dataset,
  type Distribution,
  type HistoryDetail,
  type HistoryItem,
  type Job,
  type JobState,
  type Metrics,
  type ProcessingOperation,
  type RunRequest,
  type VerificationRecord,
  type WorkerSummary,
} from './contracts';

/** Create the safe error used for malformed or incompatible API payloads. */
export const invalid = () => new Error('The API returned an invalid response.');

/**
 * Identify nonnull JSON objects while excluding arrays.
 *
 * @param value - Raw value or current selection supplied to this operation.
 */
function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === 'object' && value !== null && !Array.isArray(value);
}

/**
 * Require a plain decoded object before reading fields.
 *
 * @param value - Raw value or current selection supplied to this operation.
 * @throws Error if the response contains unsupported or inconsistent evidence.
 */
export function object(value: unknown): Record<string, unknown> {
  if (!isRecord(value)) throw invalid();
  return value;
}

/**
 * Read a JSON string without value coercion.
 *
 * @param value - Raw value or current selection supplied to this operation.
 * @throws Error if the response contains unsupported or inconsistent evidence.
 */
export function string(value: unknown): string {
  if (typeof value !== 'string') throw invalid();
  return value;
}

/**
 * Read a finite numeric measurement.
 *
 * @param value - Raw value or current selection supplied to this operation.
 * @throws Error if the response contains unsupported or inconsistent evidence.
 */
export function number(value: unknown): number {
  if (typeof value !== 'number' || !Number.isFinite(value) || value < 0)
    throw invalid();
  return value;
}

/**
 * Read a safe nonnegative integer for identifiers or accounting.
 *
 * @param value - Raw value or current selection supplied to this operation.
 * @throws Error if the response contains unsupported or inconsistent evidence.
 */
export function integer(value: unknown): number {
  const result = number(value);
  if (!Number.isInteger(result)) throw invalid();
  return result;
}

/**
 * Read a JSON boolean without truthiness conversion.
 *
 * @param value - Raw value or current selection supplied to this operation.
 * @returns Whether the stated predicate holds for the supplied values.
 * @throws Error if the response contains unsupported or inconsistent evidence.
 */
export function boolean(value: unknown): boolean {
  if (typeof value !== 'boolean') throw invalid();
  return value;
}

/**
 * Apply the element decoder only to a present value.
 *
 * @param value - Raw value or current selection supplied to this operation.
 * @param parse - Decoder invoked for the supplied wire value.
 */
export function nullable<T>(
  value: unknown,
  parse: (value: unknown) => T,
): T | null {
  return value === null ? null : parse(value);
}

/**
 * Decode every entry in an ordered API array.
 *
 * @param value - Raw value or current selection supplied to this operation.
 * @param parse - Decoder invoked for the supplied wire value.
 * @throws Error if the response contains unsupported or inconsistent evidence.
 */
export function array<T>(value: unknown, parse: (value: unknown) => T): T[] {
  if (!Array.isArray(value)) throw invalid();
  return value.map((item: unknown) => parse(item));
}

/**
 * Check the string form accepted for benchmark identifiers.
 *
 * @param value - Raw value or current selection supplied to this operation.
 */
export function isBenchmarkId(value: string) {
  return /^[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}$/iu.test(value);
}

/**
 * Require a valid benchmark identifier before it can be used in a URL or record.
 *
 * @param value - Raw value or current selection supplied to this operation.
 * @throws Error if the response contains unsupported or inconsistent evidence.
 */
function benchmarkId(value: unknown) {
  const id = string(value);
  if (!isBenchmarkId(id)) throw invalid();
  return id;
}

/**
 * Validate ordered distinct process counts within the custom schedule bounds.
 *
 * @param value - Raw value or current selection supplied to this operation.
 * @returns Validated worker counts evidence.
 * @throws Error if the response contains unsupported or inconsistent evidence.
 */
export function parseWorkerCounts(value: unknown): number[] {
  if (
    !Array.isArray(value) ||
    value.length < 1 ||
    value.length > maxCustomConfigurations
  )
    throw invalid();
  const counts = array(value, integer).sort((left, right) => left - right);
  if (
    counts.some((count) => count < 1 || count > maxCustomWorkerCount) ||
    new Set(counts).size !== counts.length
  )
    throw invalid();
  return counts;
}

/**
 * Validate timestamp text before displaying API lifecycle times.
 *
 * @param value - Raw value or current selection supplied to this operation.
 * @throws Error if the response contains unsupported or inconsistent evidence.
 */
export function timestamp(value: unknown): string {
  const result = string(value);
  if (!Number.isFinite(Date.parse(result))) throw invalid();
  return result;
}

/**
 * Read discovery metadata without treating a missing count as an empty dataset.
 * @param value Untrusted JSON from the dataset registry.
 * @returns Metadata consumed by the benchmark form.
 * @throws {Error} A required field is missing or has the wrong shape.
 */
export function parseDataset(value: unknown): Dataset {
  const data = object(value);
  return {
    ...(data.display_name !== undefined
      ? { display_name: nullable(data.display_name, string) }
      : {}),
    ...(data.source !== undefined ? { source: string(data.source) } : {}),
    ...(data.selection_mode !== undefined
      ? { selection_mode: nullable(data.selection_mode, string) }
      : {}),
    ...(data.excluded_count !== undefined
      ? { excluded_count: integer(data.excluded_count) }
      : {}),
    dataset_id: string(data.dataset_id),
    input_count: nullable(data.input_count, integer),
    total_bytes: nullable(data.total_bytes, integer),
    manifest_sha256: nullable(data.manifest_sha256, string),
    error_code: nullable(data.error_code, string),
  };
}

/** Require an operation supported by the standalone API contract. */
export function parseProcessingOperation(value: unknown): ProcessingOperation {
  if (typeof value === 'string' && Object.hasOwn(operationLabels, value))
    return value as ProcessingOperation;
  throw invalid();
}

/**
 * Decode both API request snapshots and persisted submission recovery data.
 * Server admission remains authoritative for aggregate pixel limits and discovery.
 * @param value Untrusted request document.
 * @returns Configuration for a supported processing pipeline.
 * @throws {Error} A field is missing, invalid, or outside the public API bounds.
 */
export function parseRequest(value: unknown): RunRequest {
  const data = object(value);
  const request: RunRequest = {
    dataset_id: string(data.dataset_id),
    operation: parseProcessingOperation(data.operation),
    width: integer(data.width),
    height: integer(data.height),
    repetitions: integer(data.repetitions),
    seed: integer(data.seed),
    sampling_interval: number(data.sampling_interval),
    tiny: boolean(data.tiny),
    ...(data.worker_counts === undefined
      ? {}
      : { worker_counts: parseWorkerCounts(data.worker_counts) }),
    ...(data.include_sequential === undefined
      ? {}
      : { include_sequential: boolean(data.include_sequential) }),
  };
  if (
    request.width < 1 ||
    request.width > 4096 ||
    request.height < 1 ||
    request.height > 4096 ||
    request.repetitions < (request.tiny ? 1 : 5) ||
    request.repetitions > 20 ||
    request.seed > 2 ** 32 - 1 ||
    request.sampling_interval < 0.01 ||
    request.sampling_interval > 10
  ) {
    throw invalid();
  }
  return request;
}

/**
 * Resolve the scheduled configurations including the sequential baseline when requested.
 *
 * @param request - Current request and its options.
 * @returns The ordered benchmark configuration counts, including worker zero for a sequential comparison.
 */
function requestedCounts(request: RunRequest): readonly number[] {
  const counts = request.worker_counts ?? workers;
  return request.include_sequential ? [0, ...counts] : counts;
}

/**
 * Require one of the supported benchmark lifecycle states.
 *
 * @param value - Raw value or current selection supplied to this operation.
 * @throws Error if the response contains unsupported or inconsistent evidence.
 */
function state(value: unknown): JobState {
  if (
    value === 'QUEUED' ||
    value === 'RUNNING' ||
    value === 'COMPLETED' ||
    value === 'FAILED' ||
    value === 'CANCELLED'
  )
    return value;
  throw invalid();
}

/**
 * Validate durable state and progress accounting before displaying it.
 * @param value Untrusted job snapshot.
 * @returns A known lifecycle state with bounded batch progress and explicit nulls.
 * @throws {Error} Identity, timestamps, field shapes, or batch accounting are invalid.
 */
export function parseJob(value: unknown): Job {
  const data = object(value);
  const id = benchmarkId(data.id);
  const job = {
    id,
    request: parseRequest(data.request),
    state: state(data.state),
    manifest_sha256: string(data.manifest_sha256),
    input_count: integer(data.input_count),
    created_at: timestamp(data.created_at),
    started_at: nullable(data.started_at, timestamp),
    ended_at: nullable(data.ended_at, timestamp),
    cancel_requested: boolean(data.cancel_requested),
    completed_batches: integer(data.completed_batches),
    total_batches: integer(data.total_batches),
    succeeded_images: integer(data.succeeded_images),
    failed_images: integer(data.failed_images),
    unknown_batches: integer(data.unknown_batches),
    error_code: nullable(data.error_code, string),
  };
  if (job.total_batches < 1 || job.completed_batches > job.total_batches)
    throw invalid();
  if (
    (job.request.worker_counts || job.request.include_sequential) &&
    job.total_batches !==
      requestedCounts(job.request).length * (job.request.repetitions + 1)
  )
    throw invalid();
  return job;
}

/**
 * Decode the aggregate duration statistics reported by the server.
 *
 * @param value - Raw value or current selection supplied to this operation.
 */
function distribution(value: unknown): Distribution {
  const data = object(value);
  return {
    count: integer(data.count),
    mean: nullable(data.mean, number),
    median: nullable(data.median, number),
    minimum: nullable(data.minimum, number),
    maximum: nullable(data.maximum, number),
    sample_stddev: nullable(data.sample_stddev, number),
  };
}

/**
 * Decode one configuration's measurements and availability.
 *
 * @param value - Raw value or current selection supplied to this operation.
 */
function summary(value: unknown): WorkerSummary {
  const data = object(value);
  const worker = integer(data.workers);
  return {
    workers: worker,
    measured_count: integer(data.measured_count),
    complete: boolean(data.complete),
    elapsed: nullable(data.elapsed, distribution),
    mean_throughput: nullable(data.mean_throughput, number),
    speedup: nullable(data.speedup, number),
    efficiency_percent: nullable(data.efficiency_percent, number),
    cpu_mean_core_percent: nullable(data.cpu_mean_core_percent, number),
    rss_peak_mib: nullable(data.rss_peak_mib, number),
    cpu_runs_available: integer(data.cpu_runs_available),
    memory_runs_available: integer(data.memory_runs_available),
  };
}

/**
 * Preserve server statistics while requiring one entry per worker configuration.
 * @param value Untrusted summary collection.
 * @param counts Declared worker counts in numeric order, defaulting to the v1 matrix.
 * @returns Ordered summaries with missing observations preserved as null.
 * @throws {Error} A configuration is missing, duplicated, unsupported, or malformed.
 */
export function parseSummaries(
  value: unknown,
  counts: readonly number[] = workers,
): WorkerSummary[] {
  const summaries = array(value, summary).sort(
    (left, right) => left.workers - right.workers,
  );
  if (
    summaries.length !== counts.length ||
    summaries.some((item, index) => item.workers !== counts[index])
  )
    throw invalid();
  return summaries;
}

/**
 * Check that retained records form complete compatible measurement rounds.
 *
 * @param summary - Worker configuration summary supplied by the server.
 * @param repetitions - Requested number of measured benchmark repetitions for each setting.
 */
function validMeasuredRounds(summary: WorkerSummary, repetitions: number) {
  const { measured_count: count, elapsed } = summary;
  if (
    count > repetitions ||
    summary.complete !== (count === repetitions) ||
    summary.cpu_runs_available > count ||
    summary.memory_runs_available > count
  )
    return false;
  if (count === 0) return elapsed === null;
  return elapsed?.count === count && (elapsed.mean ?? 0) > 0;
}

/**
 * Read run-level output parity evidence with version-specific validation.
 *
 * @param value - Raw value or current selection supplied to this operation.
 * @returns Validated verification evidence.
 */
function parseVerification(value: unknown): VerificationRecord {
  const data = object(value);
  const step = object(data.step);
  return {
    workers: integer(step.workers),
    repetition: integer(step.repetition),
    parity: nullable(data.parity, (value) => {
      const parity = object(value);
      return {
        verified: integer(parity.verified),
        unexpected_output: boolean(parity.unexpected_output),
        issues: array(parity.issues, (value) => {
          const issue = object(value);
          const code = string(issue.code);
          if (
            ![
              'missing_result',
              'missing_output',
              'invalid_output',
              'pixel_mismatch',
              'image_failure',
            ].includes(code)
          )
            throw invalid();
          return { index: integer(issue.index), code };
        }),
      };
    }),
  };
}

/**
 * Check configuration summaries against requested workers and the recorded baseline.
 *
 * @param version - Schema version governing the expected evidence fields.
 * @param experiment - Selected benchmark experiment and its retained context.
 * @throws Error if the response contains unsupported or inconsistent evidence.
 */
function metricCounts(
  version: 1 | 2 | 3,
  experiment: Record<string, unknown>,
): number[] {
  if (version === 1) return [...workers];
  const config = object(experiment.config);
  const counts = parseWorkerCounts(config.worker_counts);
  if (version === 2) return counts;
  if (config.include_sequential !== true) throw invalid();
  return [0, ...counts];
}

/**
 * Decode the versioned fields the dashboard consumes, without recomputing evidence.
 * The raw API link retains the complete experiment, records, and provenance.
 * @param value Untrusted metrics document.
 * @returns Version, context identity, summaries, and environment presentation fields.
 * @throws {Error} The schema version or any consumed field is invalid.
 */
export function parseMetrics(value: unknown): Metrics {
  const data = object(value);
  const version = data.schema_version;
  if (version !== 1 && version !== 2 && version !== 3) throw invalid();
  const sequential = version === 3;
  if (sequential && data.speedup_baseline !== 'sequential') throw invalid();
  const experiment = object(data.experiment);
  const counts = metricCounts(version, experiment);
  const summaries = parseSummaries(data.summaries, counts);
  const status = string(experiment.status);
  const baseline = summaries.find(
    (row) => row.workers === (sequential ? 0 : 1) && row.complete,
  );
  if (
    version !== 1 &&
    (status !== 'success' || !baseline) &&
    summaries.some(
      (summary) =>
        summary.speedup !== null || summary.efficiency_percent !== null,
    )
  )
    throw invalid();
  const context = object(experiment.context);
  const environment = object(context.environment);
  return {
    schema_version: version,
    ...(sequential && { speedup_baseline: 'sequential' as const }),
    context_id: string(data.context_id),
    summaries,
    experiment: {
      ...(experiment.experiment_id !== undefined || version !== 1
        ? { experiment_id: benchmarkId(experiment.experiment_id) }
        : {}),
      ...(sequential && {
        verification: array(experiment.records, parseVerification),
      }),
      status,
      context: {
        tiny: boolean(context.tiny),
        environment: {
          cpu_model: nullable(environment.cpu_model, string),
          logical_cpus: nullable(environment.logical_cpus, integer),
          os_name: string(environment.os_name),
          python_version: string(environment.python_version),
        },
      },
    },
  };
}

/**
 * Decode the job and available metrics used in the history list.
 *
 * @param value - Raw value or current selection supplied to this operation.
 * @returns Validated history item evidence.
 */
export function parseHistoryItem(value: unknown): HistoryItem {
  const data = object(value);
  const job = parseJob(data.job);
  return {
    job,
    summaries: nullable(data.summaries, (summaries) =>
      parseSummaries(summaries, requestedCounts(job.request)),
    ),
  };
}

/**
 * Match decoded verification records to the retained comparison schedule.
 *
 * @param result - Current observed or computed result for this boundary.
 * @param job - Verified benchmark job, when the caller has one.
 * @param counts - Observed or requested counts used by this comparison.
 * @throws Error if the response contains unsupported or inconsistent evidence.
 */
function validateVerification(
  result: Metrics,
  job: Job,
  counts: readonly number[],
) {
  const records = result.experiment.verification ?? [];
  const complete = result.experiment.status === 'success';
  if (
    records.length !== job.completed_batches ||
    records.length > job.total_batches ||
    (complete && records.length !== job.total_batches)
  )
    throw invalid();
  const reference = records[0];
  if (reference && (reference.workers !== 0 || reference.repetition !== 0))
    throw invalid();
  const slots = new Set<string>();
  for (const { workers, repetition, parity } of records) {
    const slot = `${repetition}:${workers}`;
    if (
      !counts.includes(workers) ||
      repetition > job.request.repetitions ||
      slots.has(slot)
    )
      throw invalid();
    slots.add(slot);
    if (
      parity &&
      (parity.verified + parity.issues.length !== job.input_count ||
        parity.issues.some(
          (issue, index) =>
            issue.index >= job.input_count ||
            (index > 0 &&
              issue.index <= (parity.issues[index - 1]?.index ?? -1)),
        ))
    )
      throw invalid();
    if (
      complete &&
      (!parity || parity.issues.length || parity.unexpected_output)
    )
      throw invalid();
  }
}

/**
 * Decode retained raw evidence without assuming an unsuccessful job has complete results.
 *
 * @param value - Raw value or current selection supplied to this operation.
 * @returns Validated history detail evidence.
 * @throws Error if the response contains unsupported or inconsistent evidence.
 */
export function parseHistoryDetail(value: unknown): HistoryDetail {
  const data = object(value);
  const job = parseJob(data.job);
  const result = nullable(data.result, parseMetrics);
  if (result) {
    const poolVersion = job.request.worker_counts ? 2 : 1;
    const version = job.request.include_sequential ? 3 : poolVersion;
    const requested = requestedCounts(job.request);
    if (result.schema_version !== version) throw invalid();
    if (
      version !== 1 &&
      (result.summaries.length !== requested.length ||
        result.summaries.some(
          (summary, index) =>
            summary.workers !== requested[index] ||
            !validMeasuredRounds(summary, job.request.repetitions),
        ))
    )
      throw invalid();
    if (version === 3) validateVerification(result, job, requested);
  }
  return { job, result };
}
