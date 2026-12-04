import {
  useCallback,
  useEffect,
  useLayoutEffect,
  useRef,
  useState,
} from 'react';

import { isTerminal } from '@/api/contracts';

import type { useApiHealth } from './useApiHealth';
import type { useCatalog } from '@/features/datasets/hooks/useCatalog';
import type { useHistory } from '@/features/history/hooks/useHistory';
import type { useJob } from '@/features/benchmarks/hooks/useJob';
import type { ImportFeedback } from '@/features/datasets/hooks/useDatasetImport';

/** Feature state used to derive connection and request notifications. */
export interface NotificationSources {
  readonly health: Pick<
    ReturnType<typeof useApiHealth>,
    'status' | 'checking' | 'failedAt' | 'check'
  >;
  readonly catalog: ReturnType<typeof useCatalog>;
  readonly history: ReturnType<typeof useHistory>;
  readonly execution: ReturnType<typeof useJob>;
  readonly importFeedback?: ImportFeedback | null;
}
/** Notification presentation state, including actions offered for recovery. */
type Toast = {
  readonly kind: 'failure' | 'recovery';
  readonly title: string;
  readonly message: string;
  readonly retry: boolean;
};

/**
 * Check whether the workspace has evidence or submissions to recover.
 *
 * @param execution - Benchmark request state and actions owned by the job hook.
 */
function hasRetainedWork(execution: NotificationSources['execution']) {
  return Boolean(
    execution.pending ||
    execution.recovering ||
    (execution.job && !isTerminal(execution.job.state)),
  );
}

/**
 * Check whether feature requests still need to resolve before showing a stable status.
 *
 * @param props - Inputs for this view or operation.
 * @param props.health - Current API health observations and their freshness.
 * @param props.catalog - Dataset catalog state and actions owned by the catalog hook.
 * @param props.history - Retained benchmark history state and its navigation actions.
 * @param props.execution - Benchmark request state and actions owned by the job hook.
 */
function requestsAreSettling({
  health,
  catalog,
  history,
  execution,
}: NotificationSources) {
  const verifyingJob =
    execution.polling && !execution.error && execution.verifiedAt === 0;
  return (
    health.checking ||
    catalog.loading ||
    history.loading ||
    history.detailLoading ||
    execution.busy ||
    verifyingJob
  );
}

/**
 * Combine current API and feature observations for status and notifications.
 *
 * @param props - Inputs for this view or operation.
 * @param props.health - Current API health observations and their freshness.
 * @param props.catalog - Dataset catalog state and actions owned by the catalog hook.
 * @param props.history - Retained benchmark history state and its navigation actions.
 * @param props.execution - Benchmark request state and actions owned by the job hook.
 */
function notificationAvailability({
  health,
  catalog,
  history,
  execution,
}: NotificationSources) {
  const offline = health.status.startsWith('API unavailable');
  const requestFailure = Boolean(
    catalog.error || history.error || history.detailError,
  );
  return {
    offline,
    healthy: health.status === 'API online' && !health.checking,
    requestFailure,
    meaningfulRetry:
      offline ||
      requestFailure ||
      Boolean(execution.error && hasRetainedWork(execution)),
  };
}
/** Connection and workflow states used to choose recovery messaging. */
type Availability = ReturnType<typeof notificationAvailability>;

/**
 * Map a known failure to its notification and escalation context.
 *
 * @param props - Inputs for this view or operation.
 * @param props.catalog - Dataset catalog state and actions owned by the catalog hook.
 * @param props.history - Retained benchmark history state and its navigation actions.
 * @param props.execution - Benchmark request state and actions owned by the job hook.
 * @param state - Current tracked lifecycle or feature state.
 */
function failureToast(
  { catalog, history, execution }: NotificationSources,
  state: Availability,
): Toast {
  if (state.offline) {
    return {
      kind: 'failure',
      title: 'Unable to reach the local API',
      message:
        catalog.error && history.error
          ? 'Datasets and experiment history are temporarily unavailable.'
          : 'Check that the local backend is running, then retry the connection.',
      retry: state.meaningfulRetry,
    };
  }
  return {
    kind: 'failure',
    title: 'API requests need attention',
    message:
      execution.error && !state.requestFailure
        ? execution.error
        : 'Some requests failed. Review the affected controls for recovery options.',
    retry: state.meaningfulRetry,
  };
}

/** Restore focus to the status control after a notification closes. */
function returnFocusToStatus() {
  if (document.activeElement?.closest('.api-toast')) {
    const target =
      document.querySelector<HTMLElement>('dialog[open] #import-title') ??
      document.querySelector<HTMLElement>('.workspace-connection');
    target?.focus({ preventScroll: true });
  }
}

/**
 * Own notification episodes independently of retry requests and their completion.
 * @param props - Component or hook inputs described by the parameter's shape.
 * @param availability - Derived connection and feature status used for notifications.
 * @param settling - Whether an in-flight request can still alter the current state.
 * @returns Current notification episode state and the actions owned by this hook.
 */
function useNotificationEpisode(
  props: NotificationSources,
  availability: Availability,
  settling: boolean,
) {
  const [notice, setNotice] = useState<Toast | null>(null);
  const [announcement, setAnnouncement] = useState('');
  const episode = useRef(false);
  const wasOffline = useRef(false);
  const recovered = useRef(false);
  const jobFailure = useRef<number | null>(null);
  const recoveryFocus = useRef(false);
  const { offline, healthy, requestFailure, meaningfulRetry } = availability;
  const { error: jobError, verifiedAt: jobVerifiedAt } = props.execution;
  const hasFailure = offline || requestFailure || Boolean(jobError);
  const { status, check } = props.health;
  const { title, message } = failureToast(props, availability);

  const showRecovery = useCallback((title: string, message: string) => {
    recoveryFocus.current =
      document.activeElement?.classList.contains('toast-retry') ?? false;
    setNotice({ kind: 'recovery', title, message, retry: false });
  }, []);
  useLayoutEffect(() => {
    if (notice?.kind !== 'recovery' || !recoveryFocus.current) return;
    recoveryFocus.current = false;
    document
      .querySelector<HTMLButtonElement>('.toast-dismiss')
      ?.focus({ preventScroll: true });
  }, [notice]);

  useEffect(() => {
    if (offline) wasOffline.current = true;
    if (jobError) jobFailure.current = jobVerifiedAt;
    if (hasFailure && !episode.current && status !== 'Not checked') {
      episode.current = true;
      recovered.current = false;
      setNotice({ kind: 'failure', title, message, retry: meaningfulRetry });
      setAnnouncement('An API request failed. Recovery actions are available.');
      if (!offline) void check();
    }
    if (wasOffline.current && healthy) {
      wasOffline.current = false;
      recovered.current = true;
      showRecovery('Connection restored', 'The local API is available again.');
      setAnnouncement(
        'API connection restored. Saved jobs still require their own status verification.',
      );
    }
    const jobRecovered =
      jobFailure.current === null || jobVerifiedAt > jobFailure.current;
    if (hasFailure || !healthy || settling || !jobRecovered || !episode.current)
      return;

    const announceRecovery = !recovered.current;
    episode.current = false;
    jobFailure.current = null;
    recovered.current = false;
    if (!announceRecovery) return;
    showRecovery(
      'Requests available',
      'Previously failed requests completed successfully.',
    );
    setAnnouncement('API requests are available again.');
  }, [
    offline,
    healthy,
    hasFailure,
    settling,
    jobError,
    jobVerifiedAt,
    check,
    title,
    message,
    status,
    showRecovery,
    meaningfulRetry,
  ]);
  useEffect(
    () => () => {
      episode.current = false;
    },
    [],
  );

  const dismiss = useCallback(() => {
    returnFocusToStatus();
    setNotice(null);
    setAnnouncement('');
  }, []);
  useEffect(() => {
    if (notice?.kind !== 'recovery') return;
    const timer = setTimeout(dismiss, 5000);
    return () => clearTimeout(timer);
  }, [notice, dismiss]);
  return { notice, announcement, dismiss };
}

/**
 * Refresh affected workspace data after verifying connectivity.
 *
 * @param props - Inputs for this view or operation.
 * @param props.catalog - Dataset catalog state and actions owned by the catalog hook.
 * @param props.history - Retained benchmark history state and its navigation actions.
 * @param props.health - Current API health observations and their freshness.
 */
function refreshStaleResources({
  catalog,
  history,
  health,
}: NotificationSources) {
  let requested = false;
  if (catalog.error || catalog.verifiedAt <= health.failedAt) {
    catalog.reload();
    requested = true;
  }
  if (
    history.error ||
    history.detailError ||
    history.verifiedAt <= health.failedAt
  ) {
    history.reload();
    requested = true;
  }
  return requested;
}

/**
 * Resume recoverable requests owned by the corresponding features.
 *
 * @param props - Inputs for this view or operation.
 * @param props.execution - Benchmark request state and actions owned by the job hook.
 * @param props.health - Current API health observations and their freshness.
 */
async function retryRetainedWork({ execution, health }: NotificationSources) {
  if (execution.busy || execution.coolingDown || !hasRetainedWork(execution))
    return false;
  const stale =
    execution.recovering ||
    Boolean(
      execution.job &&
      !isTerminal(execution.job.state) &&
      execution.verifiedAt <= health.failedAt,
    );
  if (!execution.error && !stale) return false;
  if (execution.pending) {
    await execution.submit(execution.pending.request);
    return false;
  }
  execution.resume();
  return true;
}

/**
 * Coordinate one health probe followed by the existing resource/job request owners.
 * @param props - Component or hook inputs described by the parameter's shape.
 * @param availability - Derived connection and feature status used for notifications.
 * @param settling - Whether an in-flight request can still alter the current state.
 * @returns Current connection retry state and the actions owned by this hook.
 */
function useConnectionRetry(
  props: NotificationSources,
  availability: Availability,
  settling: boolean,
) {
  const [phase, setPhase] = useState<'idle' | 'checking' | 'refreshing'>(
    'idle',
  );
  const retryInFlight = useRef(false);
  const mounted = useRef(true);
  const { offline, requestFailure } = availability;
  const retrying = phase !== 'idle';
  const disabled =
    retrying ||
    settling ||
    (!offline && !requestFailure && props.execution.coolingDown);
  useEffect(() => {
    mounted.current = true;
    return () => {
      mounted.current = false;
    };
  }, []);
  const finish = useCallback(() => {
    retryInFlight.current = false;
    if (mounted.current) setPhase('idle');
  }, []);
  useEffect(() => {
    if (phase === 'refreshing' && !settling) finish();
  }, [phase, settling, finish]);

  /** Run the recovery action associated with the current notification. */
  async function retry() {
    if (disabled || retryInFlight.current) return;
    retryInFlight.current = true;
    setPhase('checking');
    let refreshRequested = false;
    try {
      if (!(await props.health.check()) || !mounted.current) return;
      refreshRequested = refreshStaleResources(props);
      const resuming = await retryRetainedWork(props);
      refreshRequested = refreshRequested || resuming;
    } finally {
      if (!refreshRequested) finish();
      else if (mounted.current) setPhase('refreshing');
    }
  }
  return { retry, retrying, disabled };
}

/**
 * Present one notification with its existing request owners and explicit retry phase.
 * @param sources - Current feature states used to derive availability and notifications.
 * @returns Current notification and available dismissal or recovery actions.
 */
export function useNotifications(sources: NotificationSources) {
  const availability = notificationAvailability(sources);
  const settling = requestsAreSettling(sources);
  const api = useNotificationEpisode(sources, availability, settling);
  const [importNotice, setImportNotice] = useState<ImportFeedback | null>(null);
  useEffect(() => {
    setImportNotice(sources.importFeedback ?? null);
  }, [sources.importFeedback]);
  useEffect(() => {
    if (importNotice?.kind !== 'recovery') return;
    const timer = setTimeout(() => setImportNotice(null), 5000);
    return () => clearTimeout(timer);
  }, [importNotice]);
  // Connection failures retain priority and are never overwritten by import feedback.
  const showImport = api.notice?.kind !== 'failure' && Boolean(importNotice);
  const notice = showImport ? importNotice : api.notice;
  /** Dismiss the notification while maintaining accessible keyboard focus. */
  const dismiss = () => {
    if (!showImport) api.dismiss();
    else {
      returnFocusToStatus();
      setImportNotice(null);
    }
  };
  const { retry, retrying, disabled } = useConnectionRetry(
    sources,
    availability,
    settling,
  );
  const importAnnouncement =
    importNotice?.announce === false
      ? ''
      : `${importNotice?.title ?? ''}. ${importNotice?.message ?? ''}`;
  return {
    notice,
    announcement: showImport ? importAnnouncement : api.announcement,
    dismiss,
    retry,
    retryDisabled: disabled,
    checking: retrying || settling,
    canRetry:
      !showImport &&
      api.notice?.kind === 'failure' &&
      (api.notice.retry || availability.meaningfulRetry),
  };
}
