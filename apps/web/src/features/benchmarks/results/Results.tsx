import { lazy, Suspense, useId } from 'react';

import { operationLabels, workers, type HistoryDetail } from '@/api/contracts';
import Icon from '@/components/Icon';
import ChartBoundary from '@/components/ChartBoundary';
import { comparisonHref } from '@/components/useNavigation';

import {
  chartDefinitions,
  comparisonBaseline,
  inspectedCount,
  measuredCounts,
} from './chartData';
import ChartPanel from './ChartPanel';
import { datasetLabel, metric, timestamp } from '@/lib/format';
import WorkerSelector from './WorkerSelector';
import ResultsTable from './ResultsTable';
import OutputVerification from './OutputVerification';

const Charts = lazy(() => import('./Charts'));
/** Comparison evidence and selection callbacks shared by the results view. */
interface Props {
  readonly detail: HistoryDetail | null;
  readonly selected: number;
  readonly select: (count: number) => void;
  readonly overview?: boolean;
  readonly datasetName?: string | undefined;
}

/**
 * Present headline metrics from the selected worker configuration.
 *
 * @param props - Inputs for this view or operation.
 * @param props.detail - Retained detail for the selected benchmark, when available.
 * @param props.selected - Current selection held by the owning feature.
 * @returns The rendered view for the current inputs.
 */
export function Kpis({
  detail,
  selected: preferred,
}: Pick<Props, 'detail' | 'selected'>) {
  const summaries =
    detail?.job.state === 'COMPLETED' &&
    detail.result?.experiment.status === 'success'
      ? detail.result.summaries
      : undefined;
  const selected = inspectedCount(measuredCounts(summaries ?? []), preferred);
  const summary = summaries?.find(
    (item) => item.workers === selected && item.complete,
  );
  const runCount = summary?.measured_count ?? 0;
  const sequentialBaseline = detail?.result?.speedup_baseline === 'sequential';
  const baseline = comparisonBaseline(sequentialBaseline);
  const baselineMissing =
    Boolean(summaries) &&
    !summaries?.some(
      (item) => item.workers === baseline.workers && item.complete,
    );
  const unavailable = sequentialBaseline
    ? 'Sequential baseline unavailable'
    : 'One-worker baseline unavailable';
  const efficiencyNote =
    selected === 0
      ? 'For process-pool configurations'
      : `Relative to ideal ${selected}× scaling`;
  const values = [
    {
      icon: 'time',
      label: 'Execution time',
      value: metric(summary?.elapsed?.mean, '', 1),
      unit:
        summary?.elapsed?.mean === null || summary?.elapsed?.mean === undefined
          ? ''
          : ' s',
      note: `Mean of ${runCount} measured ${runCount === 1 ? 'run' : 'runs'}`,
    },
    {
      icon: 'speed',
      label: 'Parallel speedup',
      value: metric(summary?.speedup, '×', 2, 2),
      unit: '',
      note: baselineMissing ? unavailable : `Against ${baseline.description}`,
    },
    {
      icon: 'cpu',
      label: 'CPU utilization',
      value: metric(summary?.cpu_mean_core_percent, '%'),
      unit: '',
      note: '% of one logical core · sampled tree',
    },
    {
      icon: 'efficiency',
      label: 'Scaling efficiency',
      value: metric(summary?.efficiency_percent, '%', 1),
      unit: '',
      note: baselineMissing ? unavailable : efficiencyNote,
    },
  ] as const;
  return (
    <div className="kpi-grid" data-tour-target="overview">
      {values.map((item) => (
        <section className="card kpi" key={item.label} aria-label={item.label}>
          <h2>
            <Icon name={item.icon} />
            {item.label}
          </h2>
          <div className="kpi-number">
            {item.value}
            <span>{item.unit}</span>
          </div>
          <p>{item.note}</p>
        </section>
      ))}
    </div>
  );
}

/**
 * Render metrics, decoded-output coverage, and configuration selection for one comparison.
 *
 * @param props - Inputs for this view or operation.
 * @param props.detail - Retained detail for the selected benchmark, when available.
 * @param props.selected - Current selection held by the owning feature.
 * @param props.select - Callback that selects a retained record or configuration for inspection.
 * @param props.overview - Whether the results are rendered in the overview layout.
 * @param props.datasetName - Readable dataset label for the retained run.
 * @returns The rendered view for the current inputs.
 */
export default function Results({
  detail,
  selected: preferred,
  select,
  overview = false,
  datasetName,
}: Props) {
  const tableNote = useId();
  const valid =
    detail?.job.state === 'COMPLETED' &&
    detail.result?.experiment.status === 'success';
  const summaries = valid ? (detail.result?.summaries ?? []) : [];
  const sequentialBaseline = detail?.result?.speedup_baseline === 'sequential';
  const counts = measuredCounts(summaries);
  const selected = inspectedCount(counts, preferred);
  const operation = detail
    ? operationLabels[detail.job.request.operation]
    : undefined;
  const resultsHref = detail?.result
    ? comparisonHref(detail.job.id, true)
    : undefined;
  const environment = valid
    ? detail.result?.experiment.context.environment
    : null;
  const definitions = overview
    ? chartDefinitions.slice(0, 2)
    : chartDefinitions;
  const measurementTable = valid ? (
    <section className="card results-table" data-tour-target="compare">
      <h2>Measured results</h2>
      <p id={tableNote} className="fine-print">
        Saved comparisons show only the configurations measured in that run.
        Warm-ups excluded. Mean ± sample standard deviation (ddof = 1);
        unavailable observations stay unavailable. Ideal speedup is theoretical.
        {sequentialBaseline &&
          ' Speedup uses the measured direct sequential mean.'}
      </p>
      <ResultsTable summaries={summaries} selected={selected} select={select} />
      <p className="fine-print">
        CPU: observed process tree; 100% equals one fully used logical core. RSS
        is sampled and may miss short-lived peaks. Spawn startup and teardown
        are included in elapsed time.
      </p>
      <details className="standalone-disclosure evidence-identifiers">
        <summary className="disclosure-summary">
          Recorded environment and evidence IDs
        </summary>
        <p className="fine-print">
          {environment
            ? `${environment.cpu_model ?? 'CPU model unavailable'} · ${environment.logical_cpus ?? 'Unknown'} logical CPUs · ${environment.os_name} · Python ${environment.python_version}`
            : 'Recorded environment unavailable'}
        </p>
        <p className="fine-print">
          Dataset ID <code>{detail.job.request.dataset_id}</code> · Context{' '}
          <code>{detail.result?.context_id}</code>
        </p>
      </details>
    </section>
  ) : null;
  return (
    <>
      {!overview && (
        <div className="results-toolbar">
          <div>
            <h2>
              {detail
                ? `${datasetName ?? datasetLabel(detail.job.request.dataset_id)} · ${detail.job.input_count} images`
                : 'Measured scaling'}
            </h2>
            <p className="fine-print">
              {detail
                ? `${operation} · Accepted ${timestamp(detail.job.created_at)} · ${detail.job.request.width} × ${detail.job.request.height} px`
                : 'Choose a saved experiment or run your first benchmark.'}
            </p>
            {environment?.cpu_model && (
              <p className="comparison-host">
                Recorded on {environment.cpu_model}
              </p>
            )}
          </div>
          <WorkerSelector
            value={selected}
            counts={counts.length ? counts : workers}
            onChange={select}
          />
        </div>
      )}
      {detail?.job.request.tiny && (
        <p className="notice">
          Quick test. Use these results to check functionality. Timings are
          unsuitable for performance comparisons.
        </p>
      )}
      {valid ? (
        <ChartBoundary>
          <Suspense fallback={<output>Loading charts…</output>}>
            <Charts
              summaries={summaries}
              selected={selected}
              select={select}
              overview={overview}
              badge={operation}
              resultsHref={resultsHref}
              sequentialBaseline={sequentialBaseline}
              tableNote={tableNote}
            />
          </Suspense>
        </ChartBoundary>
      ) : (
        <div className={overview ? 'overview-charts' : 'comparison-charts'}>
          {definitions.map((definition) => (
            <ChartPanel
              key={definition.id}
              kind={definition.id}
              selected={selected}
              summaries={[]}
              overview={overview}
              badge={operation}
              resultsHref={resultsHref}
              sequentialBaseline={sequentialBaseline}
            >
              <div className="chart-canvas chart-empty">
                No complete measurements yet<span>{definition.unit}</span>
              </div>
            </ChartPanel>
          ))}
        </div>
      )}
      {!overview && measurementTable}
      {!overview && detail && <OutputVerification detail={detail} />}
      {valid && overview && (
        <details className="results-details">
          <summary className="disclosure-summary">
            Measured values and sample spread
          </summary>
          {measurementTable}
        </details>
      )}
      {detail && !valid && (
        <p className="notice">
          {detail.job.state}: complete comparison metrics are unavailable.
          Partial evidence may be inspected in the raw API record.
        </p>
      )}
    </>
  );
}
