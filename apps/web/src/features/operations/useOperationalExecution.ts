import { useCallback, useEffect, useRef, useState } from 'react';

import { ApiError } from '@/api/benchmarks';
import {
  isOperationTerminal,
  isRunId,
  operationAdmissionUnavailable,
  startOperation,
  type OperationMode,
  type OperationRequest,
} from '@/api/operations';

import type { OperationalState } from './useOperationMonitor';

const storageKey = 'tachyron.operation.v1';

/** Current-tab hint distinguishing a known run ID from uncertain admission. */
type Recovery = { mode: OperationMode; calibrationId?: string } & (
  { kind: 'accepted'; runId: string } | { kind: 'uncertain' }
);

/**
 * Read and validate operational admission recovery from this tab.
 *
 * @returns The validated local recovery hint, or an empty or absent value when it cannot be read.
 */
function recover(): Recovery | null {
  try {
    const value: unknown = JSON.parse(
      sessionStorage.getItem(storageKey) ?? 'null',
    );
    if (
      !value ||
      typeof value !== 'object' ||
      !('mode' in value) ||
      (value.mode !== 'manual' &&
        value.mode !== 'adaptive' &&
        value.mode !== 'full-calibration' &&
        value.mode !== 'reuse') ||
      !('kind' in value)
    )
      return null;
    const calibrationId =
      'calibrationId' in value &&
      typeof value.calibrationId === 'string' &&
      isRunId(value.calibrationId)
        ? value.calibrationId
        : undefined;
    if (value.mode === 'reuse' && !calibrationId) return null;
    const context: Pick<Recovery, 'mode' | 'calibrationId'> = {
      mode: value.mode,
      ...(calibrationId && { calibrationId }),
    };
    if (value.kind === 'uncertain') return { ...context, kind: value.kind };
    if (
      value.kind === 'accepted' &&
      'runId' in value &&
      typeof value.runId === 'string' &&
      isRunId(value.runId)
    ) {
      return { ...context, kind: value.kind, runId: value.runId };
    }
  } catch {
    // Storage may be disabled. The mounted workspace can still follow a run.
  }
  return null;
}

/**
 * Persist the recovery hint on a best-effort basis.
 *
 * @param value - Raw value or current selection supplied to this operation.
 */
function preserve(value: Recovery | null) {
  try {
    if (value) sessionStorage.setItem(storageKey, JSON.stringify(value));
    else sessionStorage.removeItem(storageKey);
  } catch {
    // Keep in-memory ownership when this browser disallows storage.
  }
}

/**
 * Identify refusal supported by the API contract without guessing about transport errors.
 *
 * @param error - Caught request, validation, or rendering failure.
 */
function rejection(error: unknown) {
  if (!(error instanceof ApiError)) return null;
  switch (error.status) {
    case 409:
      return 'The server declined this run because another workload is active. Wait for it to finish before starting again.';
    case 400:
    case 422:
      if (error.code === 'resource_limit') return error.message;
      return 'The server rejected this configuration. Check the dataset, dimensions, and worker count.';
    case 404:
      return 'That dataset is unavailable. Choose a registered dataset and try again.';
    case 401:
    case 403:
      return 'The server denied this request. Check your connection to the local API.';
    case 429:
      return 'The server is limiting requests. Wait before starting again.';
    case 503:
      return error.code === operationAdmissionUnavailable
        ? 'The server could not accept this run. Try again when the local API is ready.'
        : null;
    default:
      return null;
  }
}

/**
 * Own admission across dashboard navigation and remember the accepted ID through reloads.
 * @returns Admission state, the accepted run identifier, and actions to resolve local uncertainty.
 */
export function useOperationalExecution() {
  const [recovery, setRecovery] = useState(recover);
  const admission = useRef(recovery);
  const [observed, setObserved] = useState<{
    id: string;
    state: OperationalState;
  } | null>(null);
  const [sending, setSending] = useState(false);
  const [error, setError] = useState('');
  const request = useRef<AbortController | null>(null);
  const runId = recovery?.kind === 'accepted' ? recovery.runId : null;
  const status =
    observed && runId && observed.id === runId ? observed.state : null;
  const running =
    runId !== null &&
    (status === null ||
      status === 'CANCELLING' ||
      (status !== 'UNAVAILABLE' && !isOperationTerminal(status)));
  const uncertain = recovery?.kind === 'uncertain';

  useEffect(() => () => request.current?.abort(), []);

  /**
   * Update the synchronous owner, tab recovery hint, and React state together.
   *
   * @param value - Raw value or current selection supplied to this operation.
   */
  function remember(value: Recovery | null) {
    admission.current = value;
    preserve(value);
    setRecovery(value);
  }

  /**
   * Record uncertain admission before sending the operational request.
   *
   * @param body - Validated request payload for this operation.
   */
  async function start(body: OperationRequest) {
    if (
      request.current ||
      admission.current !== recovery ||
      running ||
      uncertain
    )
      return;
    const owner = new AbortController();
    request.current = owner;
    setError('');
    setSending(true);
    const unresolved: Recovery = {
      kind: 'uncertain',
      mode: body.mode,
      ...(body.mode === 'reuse' && { calibrationId: body.calibration_id }),
    };
    // Record uncertainty before dispatch. Reload cannot safely repeat a POST.
    preserve(unresolved);
    try {
      const snapshot = await startOperation(body, owner.signal);
      if (owner.signal.aborted) return;
      const accepted: Recovery = {
        ...unresolved,
        kind: 'accepted',
        runId: snapshot.run_id,
      };
      remember(accepted);
    } catch (failure) {
      if (owner.signal.aborted) return;
      const message = rejection(failure);
      if (message) {
        preserve(recovery);
        setError(message);
      } else {
        remember(unresolved);
      }
    } finally {
      if (!owner.signal.aborted) setSending(false);
      request.current = null;
    }
  }

  /** Release an unresolved local admission hint after the operator reconciles it. */
  function clearUncertainty() {
    if (!uncertain || request.current) return;
    remember(null);
  }

  const observe = useCallback((id: string, state: OperationalState) => {
    setObserved((current) =>
      current?.id === id && current.state === state ? current : { id, state },
    );
  }, []);

  return {
    runId,
    mode: recovery?.mode,
    calibrationId: recovery?.calibrationId,
    running,
    sending,
    error,
    uncertain,
    start,
    clearUncertainty,
    observe,
  };
}
