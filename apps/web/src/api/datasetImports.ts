import { ApiError } from './benchmarks';
import type { Dataset } from './contracts';
import { parseDataset } from './decode';

/** Server-side limits for reviewing and sending a folder selection. */
export interface ImportPolicy {
  max_files: number;
  max_file_bytes: number;
  max_total_bytes: number;
  metadata_bytes: number;
  receive_seconds: number;
  image_seconds: number;
}
/** Durable import receipt with operation identity and an optional registered dataset. */
export interface ImportOperation {
  operation_id: string;
  state: 'RECEIVING' | 'VALIDATING' | 'READY' | 'FAILED' | 'CANCELLED';
  cancel_requested: boolean;
  progress: {
    total_files: number | null;
    received_files: number | null;
    validated_files: number | null;
  };
  dataset: Dataset | null;
  error_code: string | null;
}
/**
 * Check whether import progress has reached a terminal state.
 *
 * @param operation - The accepted operation or its verified evidence.
 */
export const importTerminal = (operation: ImportOperation) =>
  ['READY', 'FAILED', 'CANCELLED'].includes(operation.state);
/**
 * Require a JSON object before reading its import fields.
 *
 * @param value - Raw value or current selection supplied to this operation.
 * @throws Error if the response contains unsupported or inconsistent evidence.
 */
function record(value: unknown): Record<string, unknown> {
  if (!value || typeof value !== 'object' || Array.isArray(value))
    throw new Error('Invalid import response.');
  return value as Record<string, unknown>;
}
/**
 * Require a nonnegative import count that can be represented exactly.
 *
 * @param value - Raw value or current selection supplied to this operation.
 * @throws Error if the response contains unsupported or inconsistent evidence.
 */
function count(value: unknown): number {
  if (typeof value !== 'number' || !Number.isSafeInteger(value) || value < 0)
    throw new Error('Invalid import count.');
  return value;
}
/**
 * Decode import state and reject receipts whose fields contradict that state.
 *
 * @param value - Raw value or current selection supplied to this operation.
 * @returns Validated import evidence.
 * @throws Error if the response contains unsupported or inconsistent evidence.
 */
export function parseImport(value: unknown): ImportOperation {
  const data = record(value);
  const progress = record(data.progress);
  const state = data.state;
  if (
    typeof data.operation_id !== 'string' ||
    !/^[\da-f]{8}(?:-[\da-f]{4}){3}-[\da-f]{12}$/u.test(data.operation_id) ||
    (state !== 'RECEIVING' &&
      state !== 'VALIDATING' &&
      state !== 'READY' &&
      state !== 'FAILED' &&
      state !== 'CANCELLED') ||
    typeof data.cancel_requested !== 'boolean' ||
    (data.error_code !== null && typeof data.error_code !== 'string')
  )
    throw new Error('Invalid import response.');
  const dataset = data.dataset === null ? null : parseDataset(data.dataset);
  if ((state === 'READY') !== Boolean(dataset))
    throw new Error('Invalid import registration.');
  return {
    operation_id: data.operation_id,
    state,
    cancel_requested: data.cancel_requested,
    dataset,
    error_code: data.error_code,
    progress: {
      total_files:
        progress.total_files === null ? null : count(progress.total_files),
      received_files:
        progress.received_files === null
          ? null
          : count(progress.received_files),
      validated_files:
        progress.validated_files === null
          ? null
          : count(progress.validated_files),
    },
  };
}
const messages: Record<string, string> = {
  invalid_path: 'A selected path is not portable or safe.',
  path_conflict: 'Selected paths conflict by name, case, or Unicode spelling.',
  invalid_image:
    'A selected image cannot be decoded. Review the files and start a new import.',
  unsupported_image: 'A selected image mode or frame count is unsupported.',
  resource_limit: 'An image exceeds the processing safety limits.',
  import_busy: 'Another import is active. Wait and try again.',
  dataset_id_conflict:
    'This import identifier is already registered. Choose the folder again.',
  workload_busy: 'A benchmark owns this host. Wait until it finishes.',
  upload_limit_exceeded: 'The upload exceeds a file or request limit.',
  dataset_capacity: 'Managed dataset capacity is full.',
  catalog_capacity: 'The permanent import receipt catalog is full.',
  upload_timeout: 'The upload timed out. Check its recorded status.',
  validation_timeout:
    'Image validation stalled. Check the failed receipt before starting another import.',
  request_forbidden:
    'The local API rejected this browser origin or request header.',
};
/**
 * Translate an allowlisted import error into a display message.
 *
 * @param code - Machine-readable event or failure code to validate or present.
 */
export const importMessage = (code: string | null) =>
  messages[code ?? ''] ??
  'The import failed. Check its status before starting another operation.';
/**
 * Turn an HTTP import failure response into the client error contract.
 *
 * @param response - HTTP response carrying the status, headers, or body to inspect.
 * @throws Error if the response contains unsupported or inconsistent evidence.
 */
async function failure(response: Response): Promise<never> {
  let code = '';
  try {
    const data = record(await response.json());
    if (typeof data.detail === 'string') code = data.detail;
  } catch {
    /* Untrusted error text is never displayed. */
  }
  throw new ApiError(importMessage(code), response.status, 1000, code);
}
/**
 * Send an import request with the local request marker and decode the JSON result.
 *
 * @param url - Request URL or relative API route.
 * @param signal - Abort signal owned by the caller or active request.
 * @param method - HTTP method used for the import request.
 */
async function jsonRequest(
  url: string,
  signal: AbortSignal,
  method = 'GET',
): Promise<unknown> {
  const response = await fetch(url, {
    method,
    signal: AbortSignal.any([signal, AbortSignal.timeout(10000)]),
    headers: { 'X-Tachyron-Request': '1', Accept: 'application/json' },
  });
  if (!response.ok) return failure(response);
  const body: unknown = await response.json();
  return body;
}
/**
 * Load the current folder-selection limits before reviewing files.
 *
 * @param signal - Abort signal owned by the caller or active request.
 */
export async function getImportPolicy(
  signal: AbortSignal,
): Promise<ImportPolicy> {
  const data = record(await jsonRequest('/api/dataset-imports/policy', signal));
  return {
    max_files: count(data.max_files),
    max_file_bytes: count(data.max_file_bytes),
    max_total_bytes: count(data.max_total_bytes),
    metadata_bytes: count(data.metadata_bytes),
    receive_seconds: count(data.receive_seconds),
    image_seconds: count(data.image_seconds),
  };
}
/**
 * Read the durable receipt for an admitted import.
 *
 * @param id - Stable identifier of the selected or retained entity.
 * @param signal - Abort signal owned by the caller or active request.
 */
export async function getImport(id: string, signal: AbortSignal) {
  return parseImport(
    await jsonRequest(`/api/dataset-imports/${encodeURIComponent(id)}`, signal),
  );
}
/**
 * Ask the server to cancel an import and decode its returned receipt.
 *
 * @param id - Stable identifier of the selected or retained entity.
 * @param signal - Abort signal owned by the caller or active request.
 */
export async function cancelImport(id: string, signal: AbortSignal) {
  return parseImport(
    await jsonRequest(
      `/api/dataset-imports/${encodeURIComponent(id)}/cancel`,
      signal,
      'POST',
    ),
  );
}
/**
 * Upload progress describes transfer; only a READY receipt confirms registration.
 * @param body - Validated request payload for this operation.
 * @param id - Stable identifier of the selected or retained entity.
 * @param digest - SHA-256 digest linking the reviewed import metadata to admission.
 * @param timeout - Maximum duration allowed before signalling a timeout.
 * @param signal - Abort signal owned by the caller or active request.
 * @param progress - Current backend accounting or upload progress shown by the view.
 */
export function uploadImport(
  body: FormData,
  id: string,
  digest: string,
  timeout: number,
  signal: AbortSignal,
  progress: (value: number | null) => void,
): Promise<ImportOperation> {
  return new Promise((resolve, reject) => {
    const xhr = new XMLHttpRequest();
    /** Abort the active upload request when its owner is cancelled. */
    const abort = () => xhr.abort();
    /** Detach the upload's abort listener when the request settles. */
    const clean = () => signal.removeEventListener('abort', abort);
    xhr.upload.onprogress = (event) =>
      progress(event.lengthComputable ? event.loaded / event.total : null);
    xhr.open('POST', '/api/dataset-imports');
    xhr.timeout = timeout;
    xhr.setRequestHeader('X-Tachyron-Request', '1');
    xhr.setRequestHeader('Idempotency-Key', id);
    xhr.setRequestHeader('X-Tachyron-Metadata-SHA256', digest);
    xhr.onerror = xhr.ontimeout = () => {
      clean();
      reject(
        new ApiError(
          'Upload response unconfirmed. Check the operation status.',
        ),
      );
    };
    xhr.onabort = () => {
      clean();
      reject(new DOMException('Upload stopped', 'AbortError'));
    };
    xhr.onload = () => {
      clean();
      try {
        const value: unknown = JSON.parse(xhr.responseText);
        if (xhr.status < 200 || xhr.status >= 300) {
          const data = record(value);
          reject(
            new ApiError(
              importMessage(
                typeof data.detail === 'string' ? data.detail : null,
              ),
              xhr.status,
              1000,
              typeof data.detail === 'string' ? data.detail : '',
            ),
          );
        } else resolve(parseImport(value));
      } catch {
        reject(
          new ApiError(
            'Import response unavailable. Check the operation status.',
          ),
        );
      }
    };
    signal.addEventListener('abort', abort, { once: true });
    if (signal.aborted) {
      clean();
      reject(new DOMException('Upload stopped', 'AbortError'));
      return;
    }
    xhr.send(body);
  });
}
