import { useEffect, useMemo, useRef, useState } from 'react';

import { ApiError, cancelJob, getJob, startJob } from '@/api/benchmarks';
import { isTerminal, type Job, type RunRequest } from '@/api/contracts';
import { parseRequest } from '@/api/decode';

/** Frozen benchmark request and its replay-safe idempotency key. */
interface Submission {
  key: string;
  request: RunRequest;
}
/** Session recovery hint for an accepted job or an unconfirmed submission. */
interface Recovery {
  id: string | null;
  submission: Submission | null;
}
const storageKey = 'tachyron.active.v1';
const emptyRecovery: Recovery = { id: null, submission: null };

/**
 * Validate session storage before accepting a benchmark recovery hint.
 *
 * @param stored - Session storage text, or null when no recovery hint was retained.
 */
function decodeRecovery(stored: string | null): Recovery {
  try {
    const value: unknown = JSON.parse(stored ?? 'null');
    if (typeof value !== 'object' || value === null) return emptyRecovery;
    if (
      'id' in value &&
      typeof value.id === 'string' &&
      /^[\da-f]{8}(?:-[\da-f]{4}){3}-[\da-f]{12}$/iu.test(value.id)
    )
      return { id: value.id, submission: null };
    if (
      'key' in value &&
      typeof value.key === 'string' &&
      /^[\w.-]{1,64}$/u.test(value.key) &&
      'request' in value
    )
      return {
        id: null,
        submission: { key: value.key, request: parseRequest(value.request) },
      };
  } catch {
    /* Malformed storage data cannot fabricate a job. */
  }
  return emptyRecovery;
}

/**
 * Read the current tab's recovery hint without depending on storage availability.
 *
 * @returns The validated local recovery hint, or an empty or absent value when it cannot be read.
 */
function recover(): Recovery {
  try {
    return decodeRecovery(sessionStorage.getItem(storageKey));
  } catch {
    return emptyRecovery;
  }
}

/**
 * Translate a request failure into a safe dashboard message.
 *
 * @param error - Caught request, validation, or rendering failure.
 */
const message = (error: unknown) =>
  error instanceof ApiError
    ? error.message
    : 'The request failed. Retry to recover its status.';

/**
 * Own submission recovery, one nonoverlapping polling chain, and cancellation.
 *
 * Accepted jobs and unconfirmed idempotent submissions survive same-tab reloads
 * through session storage. Polls stop at terminal states, after five consecutive
 * failures, after 30 minutes, or on unmount. Pausing polling never cancels server
 * work. Cancellation remains a request until the API reports a terminal state.
 *
 * @returns Job/actions and separate submission, transport, recovery, and cooldown states.
 */
export function useJob() {
  const recovery = useMemo(() => recover(), []);
  const [id, setId] = useState(recovery.id);
  const [job, setJob] = useState<Job | null>(null);
  const [pending, setPending] = useState(recovery.submission);
  const pendingRef = useRef(pending);
  const [error, setError] = useState('');
  const [verifiedAt, setVerifiedAt] = useState(0);
  const [storageWarning, setStorageWarning] = useState('');
  const [busy, setBusy] = useState(false);
  const [retryAt, setRetryAt] = useState(0);
  const [polling, setPolling] = useState(Boolean(recovery.id));
  const [revision, setRevision] = useState(0);
  const action = useRef<AbortController | null>(null);
  const mounted = useRef(true);

  useEffect(() => {
    if (retryAt === 0) return;
    const timer = setTimeout(
      () => setRetryAt(0),
      Math.max(0, retryAt - Date.now()),
    );
    return () => clearTimeout(timer);
  }, [retryAt]);

  useEffect(() => {
    mounted.current = true;
    return () => {
      mounted.current = false;
      action.current?.abort();
    };
  }, []);

  /**
   * Best-effort persist an accepted job ID or replay-safe submission for this tab.
   *
   * @param value - Raw value or current selection supplied to this operation.
   */
  function persist(value: Submission | { id: string }) {
    try {
      sessionStorage.setItem(storageKey, JSON.stringify(value));
    } catch {
      setStorageWarning(
        'Session recovery is unavailable. Keep this tab open until the experiment finishes.',
      );
    }
  }

  useEffect(() => {
    if (!id || !polling) return;
    const requestedId = id;
    const controller = new AbortController();
    const deadline = Date.now() + 30 * 60 * 1000;
    let timer: ReturnType<typeof setTimeout> | undefined;
    let failures = 0;

    /** Clear only the saved benchmark matching a definitively missing job. */
    function releaseMissingJob() {
      try {
        const saved = decodeRecovery(sessionStorage.getItem(storageKey));
        if (saved.id === requestedId) sessionStorage.removeItem(storageKey);
      } catch {
        setStorageWarning('Session recovery is unavailable.');
      }
      setPolling(false);
      setId(null);
      setJob(null);
    }

    /** Poll one job and stop scheduling on terminal state or ownership loss. */
    async function poll() {
      let wait = 1000;
      try {
        const current = await getJob(requestedId, controller.signal);
        if (controller.signal.aborted) return;
        setJob((previous) => latestSnapshot(previous, current));
        setVerifiedAt(performance.now());
        setError('');
        failures = 0;
        if (isTerminal(current.state)) {
          setPolling(false);
          return;
        }
      } catch (failure) {
        if (controller.signal.aborted) return;
        setVerifiedAt(0);
        failures += 1;
        setError(message(failure));
        if (failure instanceof ApiError && failure.status === 404) {
          releaseMissingJob();
          return;
        }
        if (failures >= 5) {
          setPolling(false);
          return;
        }
        wait = Math.max(
          Math.min(1000 * 2 ** failures, 30000),
          failure instanceof ApiError ? failure.retryAfter : 1000,
        );
      }
      if (Date.now() >= deadline) {
        setError(
          'Status polling paused after 30 minutes. The server may still be running; resume to check.',
        );
        setPolling(false);
        return;
      }
      timer = setTimeout(requestPoll, wait);
    }

    /** Schedule polling with a user-visible handler for unexpected rejection. */
    function requestPoll() {
      poll().catch(() => setError('Unable to poll this experiment.'));
    }

    requestPoll();
    return () => {
      controller.abort();
      clearTimeout(timer);
    };
  }, [id, polling, revision]);

  /**
   * Preserve ambiguous acceptance; only explicit client rejections release the key.
   * @param failure - Failure received from the current request.
   */
  function recordSubmissionFailure(failure: unknown) {
    setVerifiedAt(0);
    setError(message(failure));
    if (!(failure instanceof ApiError) || failure.status < 400) return;
    setRetryAt(Date.now() + failure.retryAfter);
    if (failure.status >= 500) return;
    pendingRef.current = null;
    setPending(null);
    try {
      sessionStorage.removeItem(storageKey);
    } catch {
      setStorageWarning('Session recovery is unavailable.');
    }
  }

  /**
   * Persist the idempotent input before sending it and retain uncertain acceptance for recovery.
   *
   * @param request - Current request and its options.
   */
  async function submit(request: RunRequest) {
    if (
      action.current ||
      (job && !isTerminal(job.state)) ||
      (id && !job) ||
      Date.now() < retryAt
    )
      return;
    const controller = new AbortController();
    action.current = controller;
    const submission = pendingRef.current ?? {
      key: crypto.randomUUID(),
      request,
    };
    pendingRef.current = submission;
    setPending(submission);
    persist(submission);
    setBusy(true);
    setError('');
    setVerifiedAt(0);
    try {
      const accepted = await startJob(
        submission.request,
        submission.key,
        controller.signal,
      );
      if (!mounted.current) return;
      setJob(accepted);
      setVerifiedAt(performance.now());
      setId(accepted.id);
      persist({ id: accepted.id });
      pendingRef.current = null;
      setPending(null);
      setPolling(!isTerminal(accepted.state));
      setRevision((value) => value + 1);
    } catch (failure) {
      if (!mounted.current) return;
      recordSubmissionFailure(failure);
    } finally {
      action.current = null;
      if (mounted.current) setBusy(false);
    }
  }

  /** Ask the API to cancel the current job without inferring completion from acceptance. */
  async function cancel() {
    if (!job || isTerminal(job.state) || action.current) return;
    const controller = new AbortController();
    action.current = controller;
    setBusy(true);
    setVerifiedAt(0);
    try {
      const current = await cancelJob(job.id, controller.signal);
      if (!mounted.current) return;
      setJob((previous) => latestSnapshot(previous, current));
      setVerifiedAt(performance.now());
      if (isTerminal(current.state)) setPolling(false);
      setError('');
    } catch (failure) {
      if (mounted.current) {
        setVerifiedAt(0);
        setError(message(failure));
      }
    } finally {
      action.current = null;
      if (mounted.current) setBusy(false);
    }
  }

  /** Start a fresh polling attempt for the retained job. */
  function resume() {
    setVerifiedAt(0);
    setError('');
    setPolling(true);
    setRevision((value) => value + 1);
  }
  return {
    job,
    pending,
    busy,
    error,
    verifiedAt,
    storageWarning,
    polling,
    submit,
    cancel,
    resume,
    recovering: Boolean(id && !job),
    coolingDown: retryAt > 0,
  };
}

/**
 * Retains a newer terminal/progress/cancellation acknowledgement over an older reply.
 * @param previous - Previously verified evidence or selection, if available.
 * @param current - Current verified evidence or selection.
 */
function latestSnapshot(previous: Job | null, current: Job): Job {
  if (previous?.id !== current.id) return current;
  if (
    isTerminal(previous.state) ||
    previous.completed_batches > current.completed_batches
  )
    return previous;
  if (
    previous.cancel_requested &&
    !current.cancel_requested &&
    !isTerminal(current.state)
  )
    return previous;
  return current;
}
