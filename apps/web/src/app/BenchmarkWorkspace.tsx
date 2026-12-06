import { useState, type ReactNode } from 'react';
import { isTerminal, type Dataset } from '@/api/contracts';
import type { View } from '@/components/useNavigation';

import EndpointDiagnostics from '@/features/diagnostics/EndpointDiagnostics';
import Comparison from '@/features/history/Comparison';
import AllWorkerResults from '@/features/history/AllWorkerResults';
import {
  inspectedCount,
  measuredCounts,
} from '@/features/benchmarks/results/chartData';
import History from '@/features/history/History';
import JobForm from '@/features/benchmarks/experiments/JobForm';
import JobProgress from '@/features/benchmarks/experiments/JobProgress';
import Results, { Kpis } from '@/features/benchmarks/results/Results';
import ComparisonContext from '@/features/benchmarks/results/ComparisonContext';
import type { useHistory } from '@/features/history/hooks/useHistory';
import type { useJob } from '@/features/benchmarks/hooks/useJob';
import type { useApiHealth } from '@/features/diagnostics/hooks/useApiHealth';

import LiveWorkerMonitor from '@/features/operations/LiveWorkerMonitor';
import {
  OperationStatus,
  type ExecutionMode,
} from '@/features/operations/OperationControls';
import { useOperationalExecution } from '@/features/operations/useOperationalExecution';
import { datasetLabel } from '@/lib/format';

/** Feature state and handlers shared by the workspace views. */
interface Props {
  readonly importAction?: ReactNode;
  readonly importing?: boolean;
  readonly view: View;
  readonly tourView: View | undefined;
  readonly workerResults: boolean;
  readonly comparisonId: string | null;
  readonly navigate: (view: View) => void;
  readonly datasets: Dataset[];
  readonly datasetError: string;
  readonly retryDatasets: () => void;
  readonly execution: ReturnType<typeof useJob>;
  readonly active: boolean;
  readonly history: ReturnType<typeof useHistory>;
  readonly selected: number;
  readonly select: (workers: number) => void;
  readonly datasetId: string;
  readonly selectDataset: (id: string) => void;
  readonly health: ReturnType<typeof useApiHealth>;
  readonly jobVerified: boolean;
}

/**
 * Compose workspace views and keep operational admission mounted across navigation.
 * @param props - Inputs for this view or operation.
 * @param props.view - Current workspace destination selected by routing.
 * @param props.tourView - Temporary walkthrough destination that leaves the route intact.
 * @param props.workerResults - Whether the route opens the full worker result view.
 * @param props.comparisonId - Identifier of the experiment selected by the URL.
 * @param props.navigate - Callback that changes the current workspace route.
 * @param props.datasets - Currently available registered datasets.
 * @param props.datasetError - Safe message from the current dataset catalog request.
 * @param props.retryDatasets - Action that reloads the current registered dataset catalog.
 * @param props.execution - Benchmark request state and actions owned by the job hook.
 * @param props.active - Whether a benchmark still owns the workspace configuration.
 * @param props.history - Retained benchmark history state and its navigation actions.
 * @param props.selected - Current selection held by the owning feature.
 * @param props.select - Callback that selects a retained record or configuration for inspection.
 * @param props.datasetId - Identifier of the registered dataset.
 * @param props.selectDataset - Callback that changes the selected registered dataset.
 * @param props.health - Current API health observations and their freshness.
 * @param props.jobVerified - Whether the current job response is verified against recent connectivity evidence.
 * @param props.importAction - UI action that opens the dataset import workflow.
 * @param props.importing - Whether a dataset import currently owns the workflow.
 * @returns The rendered view for the current inputs.
 */
export default function BenchmarkWorkspace({
  view,
  tourView,
  workerResults,
  comparisonId,
  navigate,
  datasets,
  datasetError,
  retryDatasets,
  execution,
  active,
  history,
  selected,
  select,
  datasetId,
  selectDataset,
  health,
  jobVerified,
  importAction,
  importing = false,
}: Props) {
  const operations = useOperationalExecution();
  const [mode, setMode] = useState<ExecutionMode>(
    operations.mode ?? 'benchmark',
  );
  const [calibrationId, setCalibrationId] = useState(
    operations.calibrationId ?? '',
  );
  const [showOperationalRuns, setShowOperationalRuns] = useState(false);
  const benchmarkOwnsMode = Boolean(execution.pending) || active;
  const formMode = benchmarkOwnsMode ? 'benchmark' : mode;
  const benchmark = formMode === 'benchmark';
  const names = new Map(
    datasets.map((dataset) => [dataset.dataset_id, dataset.display_name]),
  );
  const nameDataset = (id: string) => datasetLabel(id, names.get(id));
  const inspectionCounts = measuredCounts(
    history.detail?.result?.summaries ?? [],
  );
  const formDisabled =
    execution.busy || active || execution.coolingDown || importing;
  const operationsBusy = operations.sending || operations.running;
  /**
   * Populate Reuse controls and move focus to configuration for operator review.
   *
   * @param source - Identifier of the selected calibration.
   * @param dataset - Registered dataset identifier associated with that calibration.
   */
  function reuseSelection(source: string, dataset: string) {
    setCalibrationId(source);
    selectDataset(dataset);
    setMode('reuse');
    document.getElementById('experiment-configuration')?.focus();
  }
  const form = (destination: View) => (
    <JobForm
      datasets={datasets}
      datasetError={datasetError}
      retryDatasets={retryDatasets}
      disabled={
        formDisabled || (destination === 'experiments' && operationsBusy)
      }
      {...(destination === 'experiments' && {
        controls: {
          value: formMode,
          locked: benchmarkOwnsMode || importing || operations.sending,
          select: setMode,
          execution: operations,
          calibrationId,
          setCalibrationId,
        },
      })}
      importAction={destination === 'experiments' ? importAction : undefined}
      pending={execution.pending?.request}
      submit={execution.submit}
      datasetId={datasetId}
      selectDataset={selectDataset}
      compact={destination === 'overview'}
      selectedWorker={inspectedCount(inspectionCounts, selected)}
      {...(inspectionCounts.length > 0 && { inspectionCounts })}
      selectWorker={select}
    />
  );
  const records = (destination: View) => (
    <History
      items={history.items}
      nameDataset={nameDataset}
      selectedId={history.selectedId}
      select={(id) => {
        history.select(id);
        if (destination === 'overview') navigate('compare');
      }}
      loading={history.loading}
      initialLoading={history.initialLoading}
      offset={history.offset}
      setOffset={history.setOffset}
      compact={destination === 'overview'}
      worker={selected}
      error={history.error}
      retry={history.reload}
    />
  );

  /** Render real workspace content for the current route or a tour destination. */
  function workspace(destination: View) {
    if (destination === 'overview')
      return (
        <>
          {history.detail && (
            <ComparisonContext
              detail={history.detail}
              datasetName={nameDataset(history.detail.job.request.dataset_id)}
            />
          )}
          <Kpis detail={history.detail} selected={selected} />
          <Results
            detail={history.detail}
            selected={selected}
            select={select}
            overview
          />
          <div className="overview-bottom">
            {records(destination)}
            {form(destination)}
          </div>
        </>
      );

    if (destination === 'experiments')
      return (
        <div className="stack experiment-workspace">
          {form(destination)}
          <div className="stack" data-tour-target="execution">
            {benchmark && (
              <JobProgress
                job={execution.job}
                nameDataset={nameDataset}
                busy={execution.busy}
                cancel={execution.cancel}
                verified={jobVerified}
                recovering={execution.recovering}
                pending={Boolean(execution.pending)}
                error={execution.error}
                retryStatus={
                  execution.recovering ||
                  (execution.job && !isTerminal(execution.job.state))
                    ? execution.resume
                    : undefined
                }
              />
            )}
            {/* Keep the monitor mounted so switching modes preserves the attachment. */}
            <details
              className="experiment-monitor"
              open={!benchmark || showOperationalRuns}
              onToggle={(event) => {
                if (benchmark) setShowOperationalRuns(event.currentTarget.open);
              }}
            >
              <summary className="disclosure-summary" hidden={!benchmark}>
                {operations.running
                  ? 'Active operational run'
                  : 'Operational runs'}
              </summary>
              <div className="stack">
                <OperationStatus execution={operations} />
                <LiveWorkerMonitor
                  key={operations.runId}
                  acceptedRunId={operations.runId}
                  locked={operations.running}
                  onState={operations.observe}
                  onReuse={reuseSelection}
                  nameDataset={nameDataset}
                  reuseDisabled={formDisabled || operationsBusy}
                />
              </div>
            </details>
          </div>
        </div>
      );

    if (destination === 'api')
      return <EndpointDiagnostics reportConnection={health.report} />;

    if (destination === view && workerResults)
      return (
        <AllWorkerResults
          id={comparisonId}
          history={history}
          selected={selected}
          select={select}
          nameDataset={nameDataset}
        />
      );

    return (
      <Comparison
        history={history}
        nameDataset={nameDataset}
        selected={selected}
        select={select}
        historyView={destination === 'history'}
        pinned={destination === view && Boolean(comparisonId)}
      >
        {destination === 'history' && records(destination)}
      </Comparison>
    );
  }

  // Keep the real route mounted so a walkthrough cannot discard its draft or selection.
  const destinations =
    tourView && tourView !== view ? [view, tourView] : [view];
  return destinations.map((destination) => (
    <div
      key={destination}
      data-workspace-view
      hidden={destination !== (tourView ?? view)}
    >
      {workspace(destination)}
    </div>
  ));
}
