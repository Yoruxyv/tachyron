import { useCallback, useEffect, useRef, useState } from 'react';
import { useDatasetImport } from '@/features/datasets/hooks/useDatasetImport';
import { isTerminal, type Dataset } from '@/api/contracts';
import { useNavigation } from '@/components/useNavigation';
import { workspaceScrollPane } from '@/components/workspaceScroll';
import { useCatalog } from '@/features/datasets/hooks/useCatalog';
import { useHistory } from '@/features/history/hooks/useHistory';
import { useJob } from '@/features/benchmarks/hooks/useJob';
import { useApiHealth } from '@/features/diagnostics/hooks/useApiHealth';

/** Benchmark job state and actions owned by the job hook. */
type Execution = ReturnType<typeof useJob>;

/**
 * Derive workspace locking and history refresh signals from benchmark ownership.
 *
 * @param props - Inputs for this view or operation.
 * @param props.job - Verified benchmark job, when the caller has one.
 * @param props.recovering - Whether the feature is reconciling saved request or operation state.
 * @param props.busy - Whether the owning feature is currently performing an action.
 * @param props.pending - Submission awaiting confirmation or the next recovery action.
 */
function executionState({ job, recovering, busy, pending }: Execution) {
  const running = job !== null && !isTerminal(job.state);
  const active = recovering || running;
  return {
    running,
    active,
    terminalId: job && !running ? job.id : null,
    configurationLocked: active || busy || Boolean(pending),
  };
}

/**
 * Check whether the job response is newer than the last connectivity failure.
 *
 * @param execution - Benchmark request state and actions owned by the job hook.
 * @param health - Current API health observations and their freshness.
 */
function isJobVerified(
  execution: Execution,
  health: ReturnType<typeof useApiHealth>,
) {
  return (
    health.status === 'API online' &&
    !health.checking &&
    !execution.error &&
    execution.verifiedAt > health.failedAt
  );
}

/**
 * Resolve the input identity, preserving the one bound to an unconfirmed submission.
 *
 * @param datasets - Currently available registered datasets.
 * @param selected - Current selection held by the owning feature.
 * @param pending - Submission awaiting confirmation or the next recovery action.
 */
function selectedDatasetId(
  datasets: readonly Dataset[],
  selected: string,
  pending: Execution['pending'],
) {
  if (pending) return pending.request.dataset_id;
  if (selected) return selected;
  return (
    datasets.find(
      (dataset) =>
        dataset.error_code === null && (dataset.input_count ?? 0) > 0,
    )?.dataset_id ?? ''
  );
}

/** Move focus to the landmark and scroll using the current motion preference. */
function backToTop() {
  document.getElementById('main-content')?.focus({ preventScroll: true });
  workspaceScrollPane()?.scrollTo({
    top: 0,
    behavior: window.matchMedia('(prefers-reduced-motion: reduce)').matches
      ? 'auto'
      : 'smooth',
  });
}

/**
 * Compose navigation, benchmark recovery, datasets, history, and API health for the shell.
 *
 * @returns Navigation and feature state, derived locking, selection, and workspace actions.
 */
export function useWorkspace() {
  const { view, workerResults, comparisonId, diagnostic, navigate } =
    useNavigation();
  const catalog = useCatalog();
  const execution = useJob();
  const state = executionState(execution);
  const history = useHistory(state.terminalId, comparisonId);

  /**
   * Select retained results and clear an incompatible route-specific selection.
   *
   * @param id - Stable identifier of the selected or retained entity.
   */
  function selectComparison(id: string) {
    history.select(id);
    if (comparisonId) navigate('compare');
  }
  const health = useApiHealth(
    Math.max(catalog.verifiedAt, history.verifiedAt, execution.verifiedAt),
  );
  const checkHealth = health.check;
  const initialView = useRef(view);
  useEffect(() => {
    if (initialView.current !== 'api') void checkHealth();
  }, [checkHealth]);
  const [selected, setSelected] = useState<number>(4);
  const [datasetId, setDatasetId] = useState('');
  const acceptImported = catalog.acceptImported;
  const imported = useCallback(
    (dataset: Dataset) => {
      acceptImported(dataset);
      if (!state.configurationLocked) setDatasetId(dataset.dataset_id);
    },
    [acceptImported, state.configurationLocked],
  );
  const importer = useDatasetImport(imported);
  const selectedDataset = selectedDatasetId(
    catalog.datasets,
    datasetId,
    execution.pending,
  );

  const jobVerified = isJobVerified(execution, health);

  return {
    view,
    workerResults,
    comparisonId,
    diagnostic,
    navigate,
    catalog,
    importer,
    execution,
    history: { ...history, select: selectComparison },
    health,
    selected,
    selectWorker: setSelected,
    datasetId: selectedDataset,
    selectDataset: setDatasetId,
    active: state.active,
    configurationLocked: state.configurationLocked || importer.busy,
    jobVerified,
    confirmedActive: jobVerified && state.running,
    backToTop,
  };
}
