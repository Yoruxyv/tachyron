import {
  array,
  invalid,
  parseDataset,
  parseHistoryDetail,
  parseHistoryItem,
  parseJob,
} from './decode';
import type { RunRequest } from './contracts';

/** A sanitized transport failure with HTTP status and retry delay in milliseconds. */
export class ApiError extends Error {
  /**
   * Initialize the instance with the supplied dependencies.
   *
   * @param message - Safe feedback text to show to the user.
   * @param status - Reported lifecycle or transport status.
   * @param retryAfter - Server- or client-derived retry delay.
   * @param code - Machine-readable event or failure code to validate or present.
   */
  constructor(
    message: string,
    readonly status = 0,
    readonly retryAfter = 1000,
    readonly code = '',
  ) {
    super(message);
  }
}
const messages: Record<number, string> = {
  404: 'This dataset or experiment is no longer available.',
  409: 'This experiment is not ready, or its submission key conflicts. Refresh its status.',
  422: 'The server rejected this configuration. Check the dataset and benchmark settings.',
  429: 'The benchmark queue is full. Wait before submitting again.',
  503: 'Benchmark storage or coordination is unavailable. Try again shortly.',
};

/**
 * Read an allowlisted admission code without exposing arbitrary response text.
 *
 * @param response - HTTP response carrying the status, headers, or body to inspect.
 * @param unavailableCode - Caller-allowlisted service unavailable code.
 * @returns The recognized refusal code, or an unavailable value if the payload does not establish it.
 */
async function readAdmissionCode(response: Response, unavailableCode?: string) {
  if (response.redirected) return '';
  const expected = response.status === 422 ? 'resource_limit' : unavailableCode;
  if ((response.status !== 422 && response.status !== 503) || !expected)
    return '';
  try {
    const body: unknown = await response.json();
    if (
      typeof body === 'object' &&
      body !== null &&
      'detail' in body &&
      body.detail === expected
    )
      return expected;
  } catch {
    /* A missing or unreadable error body conveys no admission outcome. */
  }
  return '';
}

/**
 * Request same-origin JSON with owner cancellation and a ten-second timeout.
 * Only a caller's allowlisted code can be retained from an error body.
 * Retry-After accepts seconds or a date and is bounded to 1–60 seconds.
 * @param url API route, with caller-controlled identifiers encoded.
 * @param parse Decoder for fields consumed by the dashboard.
 * @param signal Owner cancellation, including unmount and selection changes.
 * @param init HTTP method, body, and headers.
 * @param unavailableCode Exact 503 detail with a known meaning for this request.
 * @returns Validated application data.
 * @throws {ApiError} Transport, HTTP, JSON, or response validation fails.
 * @throws {Error} Caller cancellation propagates without becoming a transport error.
 */
export async function request<T>(
  url: string,
  parse: (body: unknown) => T,
  signal: AbortSignal,
  init: RequestInit = {},
  unavailableCode?: string,
): Promise<T> {
  let response: Response;
  try {
    response = await fetch(url, {
      ...init,
      signal: AbortSignal.any([signal, AbortSignal.timeout(10000)]),
      headers: {
        Accept: 'application/json',
        'X-Tachyron-Request': '1',
        ...init.headers,
      },
    });
  } catch (error) {
    if (signal.aborted) throw error;
    throw new ApiError(
      'The API could not be reached within 10 seconds. Check the local server and retry.',
    );
  }
  if (!response.ok) {
    const header = response.headers.get('Retry-After');
    const seconds = header === null ? NaN : Number(header);
    const dateDelay = header === null ? NaN : Date.parse(header) - Date.now();
    const delay = Number.isFinite(seconds) ? seconds * 1000 : dateDelay;
    const code = await readAdmissionCode(response, unavailableCode);
    const message =
      code === 'resource_limit'
        ? 'The configuration exceeds a processing resource limit. Try a smaller dataset or smaller output dimensions.'
        : (messages[response.status] ?? 'The API request failed. Try again.');
    throw new ApiError(
      message,
      response.status,
      Number.isFinite(delay) ? Math.max(1000, Math.min(delay, 60000)) : 1000,
      code,
    );
  }
  try {
    const body: unknown = await response.json();
    return parse(body);
  } catch {
    throw new ApiError(
      'The API returned an invalid response. Retry or check the server version.',
    );
  }
}
/**
 * Read the operator-owned frozen registry without sending filesystem paths.
 * @param signal - Abort signal owned by the caller or active request.
 */
export const getDatasets = (signal: AbortSignal) =>
  request('/api/datasets', (body) => array(body, parseDataset), signal);

/**
 * Read 20 terminal comparisons, keeping independent contexts separate.
 * @param signal - Abort signal owned by the caller or active request.
 * @param offset - Number of retained records to skip.
 */
export const getHistory = (signal: AbortSignal, offset = 0) =>
  request(
    `/api/benchmarks?limit=20&offset=${offset}`,
    (body) => array(body, parseHistoryItem),
    signal,
  );

/**
 * Read one retained comparison with its available raw and summarized evidence.
 *
 * @param id - Stable identifier of the selected or retained entity.
 * @param signal - Abort signal owned by the caller or active request.
 */
export const getDetail = (id: string, signal: AbortSignal) =>
  request(
    `/api/benchmarks/${encodeURIComponent(id)}`,
    (body) => {
      const detail = parseHistoryDetail(body);
      if (detail.job.id !== id) throw invalid();
      return detail;
    },
    signal,
  );

/**
 * Read the current benchmark job without starting, resuming, or cancelling it.
 *
 * @param id - Stable identifier of the selected or retained entity.
 * @param signal - Abort signal owned by the caller or active request.
 */
export const getJob = (id: string, signal: AbortSignal) =>
  request(`/api/jobs/${encodeURIComponent(id)}`, parseJob, signal);

/**
 * Submit or recover one idempotent comparison. HTTP 202 means acceptance only.
 * @param body Benchmark configuration with the selected processing pipeline.
 * @param key Retained identity; retries must reuse the same request body and key.
 * @param signal Submission owner's cancellation.
 * @returns The server's durable job snapshot.
 * @throws {ApiError} Admission, transport, or response validation fails.
 */
export const startJob = (body: RunRequest, key: string, signal: AbortSignal) =>
  request(
    '/api/jobs',
    (value) => {
      const job = parseJob(value);
      if (job.request.operation !== body.operation) throw invalid();
      return job;
    },
    signal,
    {
      method: 'POST',
      headers: { 'Content-Type': 'application/json', 'Idempotency-Key': key },
      body: JSON.stringify(body),
    },
  );

/**
 * Request cooperative cancellation; a running batch can still finish first.
 * @param id - Stable identifier of the selected or retained entity.
 * @param signal - Abort signal owned by the caller or active request.
 */
export const cancelJob = (id: string, signal: AbortSignal) =>
  request(`/api/jobs/${encodeURIComponent(id)}/cancel`, parseJob, signal, {
    method: 'POST',
  });
