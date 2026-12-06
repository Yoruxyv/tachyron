import { lazy, Suspense, useState } from 'react';

import { operationLabels, type HistoryDetail } from '@/api/contracts';
import ChartBoundary from '@/components/ChartBoundary';
import Select from '@/components/Select';
import { comparisonHref } from '@/components/useNavigation';
import {
  chartDefinitions,
  chartValues,
  configurationLabel,
  inspectedCount,
  measuredCounts,
  type ChartMetric,
} from '@/features/benchmarks/results/chartData';
import ResultsTable from '@/features/benchmarks/results/ResultsTable';
import OutputVerification from '@/features/benchmarks/results/OutputVerification';
import { metric, timestamp } from '@/lib/format';

import type { useHistory } from './hooks/useHistory';
import './all-worker-results.css';

const MetricChart = lazy(() =>
  import('@/features/benchmarks/results/Charts').then(({ MetricChart }) => ({
    default: MetricChart,
  })),
);
const metricOptions = chartDefinitions.map(({ id, title }) => ({
  value: id,
  label: title,
}));

/**
 * Describe the retained experiment and the provenance available in its results.
 *
 * @param props - Inputs for this view or operation.
 * @param props.detail - Retained detail for the selected benchmark, when available.
 * @param props.datasetName - Readable label for the dataset used in the run.
 * @returns The rendered view for the current inputs.
 */
function EvidenceHeader({
  detail,
  datasetName,
}: {
  readonly detail: HistoryDetail;
  readonly datasetName: string;
}) {
  const { job, result } = detail;
  const environment = result?.experiment.context.environment;
  const poolSource = job.request.worker_counts
    ? 'Custom benchmark v2'
    : 'Benchmark v1';
  const source = job.request.include_sequential
    ? 'Sequential comparison v3'
    : poolSource;
  return (
    <section
      className="card worker-results-source"
      aria-labelledby="worker-evidence-heading"
    >
      <div className="panel-heading">
        <div>
          <h2 id="worker-evidence-heading">{datasetName}</h2>
          <p>
            {job.input_count} images · {operationLabels[job.request.operation]}{' '}
            · {job.request.width} × {job.request.height} px
          </p>
        </div>
        <span className="badge">{source}</span>
      </div>
      <details className="standalone-disclosure evidence-identifiers">
        <summary className="disclosure-summary">
          Saved run identity and environment
        </summary>
        <dl className="worker-evidence">
          <div>
            <dt>Dataset ID</dt>
            <dd className="mono">{job.request.dataset_id}</dd>
          </div>
          <div>
            <dt>Saved job</dt>
            <dd className="mono">{job.id}</dd>
          </div>
          {result?.experiment.experiment_id && (
            <div>
              <dt>Experiment</dt>
              <dd className="mono">{result.experiment.experiment_id}</dd>
            </div>
          )}
          <div>
            <dt>Outcome</dt>
            <dd>
              {job.state} · Accepted {timestamp(job.created_at)}
            </dd>
          </div>
          {environment && (
            <div>
              <dt>Recorded environment</dt>
              <dd>
                {environment.cpu_model ?? 'CPU model unavailable'} ·{' '}
                {environment.logical_cpus ?? 'Unknown'} logical CPUs ·{' '}
                {environment.os_name} · Python {environment.python_version}
              </dd>
            </div>
          )}
          {result && (
            <div>
              <dt>Context</dt>
              <dd className="mono">{result.context_id}</dd>
            </div>
          )}
        </dl>
      </details>
      <a
        className="worker-results-link"
        href={`/api/benchmarks/${encodeURIComponent(job.id)}`}
        target="_blank"
        rel="noreferrer"
      >
        Open raw API evidence <span aria-hidden="true">↗</span>
      </a>
    </section>
  );
}

/**
 * Display the full worker comparison and metric context for retained evidence.
 *
 * @param props - Inputs for this view or operation.
 * @param props.detail - Retained detail for the selected benchmark, when available.
 * @param props.selected - Current selection held by the owning feature.
 * @param props.select - Callback that selects a retained record or configuration for inspection.
 * @returns The rendered view for the current inputs.
 */
function FullComparison({
  detail,
  selected: preferred,
  select,
}: {
  readonly detail: HistoryDetail;
  readonly selected: number;
  readonly select: (count: number) => void;
}) {
  const [kind, setKind] = useState<ChartMetric>('elapsed');
  const [sortByValue, setSortByValue] = useState(false);
  const summaries = detail.result?.summaries ?? [];
  const counts = measuredCounts(summaries);
  const sequentialBaseline = detail.result?.speedup_baseline === 'sequential';
  const selected = inspectedCount(counts, preferred);
  const included = summaries.filter((item) => counts.includes(item.workers));
  const tableRows = sortByValue
    ? [...included].sort((left, right) => {
        const a =
          chartValues([left], kind, [left.workers], true)[0] ?? Infinity;
        const b =
          chartValues([right], kind, [right.workers], true)[0] ?? Infinity;
        return a === b ? left.workers - right.workers : a - b;
      })
    : included;
  const selectedRow = included.find((item) => item.workers === selected);

  if (!counts.length)
    return (
      <p className="notice">
        No measured repetitions are available for this benchmark.
      </p>
    );

  return (
    <>
      <div className="worker-results-controls">
        <div className="form-field">
          <label htmlFor="worker-results-metric">Chart metric</label>
          <Select
            id="worker-results-metric"
            label="Chart metric"
            value={kind}
            options={metricOptions}
            onChange={(value) => {
              const option = chartDefinitions.find(
                (definition) => definition.id === value,
              );
              if (option) setKind(option.id);
            }}
          />
        </div>
        {selectedRow && (
          <p className="fine-print">
            Inspecting {configurationLabel(selected)} ·{' '}
            {selectedRow.measured_count} measured{' '}
            {selectedRow.measured_count === 1 ? 'round' : 'rounds'} ·{' '}
            {metric(selectedRow.elapsed?.mean, ' s')} mean wall time
          </p>
        )}
      </div>
      <div className="worker-chart-scroll">
        <div style={{ minWidth: Math.max(0, counts.length - 3) * 79 + 160 }}>
          <ChartBoundary>
            <Suspense fallback={<output>Loading chart…</output>}>
              <MetricChart
                kind={kind}
                selected={selected}
                select={select}
                summaries={included}
                full
                sequentialBaseline={sequentialBaseline}
              />
            </Suspense>
          </ChartBoundary>
        </div>
      </div>
      <section className="card results-table">
        <div className="panel-heading">
          <h2>Measured results</h2>
          <button
            type="button"
            aria-pressed={sortByValue}
            onClick={() => setSortByValue((current) => !current)}
          >
            Sort by chart metric
          </button>
        </div>
        <p id="comparison-table-note" className="fine-print">
          Values exclude warm-ups. Spread is sample standard deviation. Missing
          values are labeled unavailable.
        </p>
        <ResultsTable
          summaries={tableRows}
          selected={selected}
          select={select}
        />
        <p className="fine-print">
          Worker counts are requested pool sizes. Elapsed time includes pool
          startup and teardown. Throughput is the mean of per-run image rates.
          CPU is sampled across the process tree, where 100% equals one logical
          core. RSS sums observed resident memory and can miss short peaks.
          {sequentialBaseline
            ? ' Speedup and pool efficiency use the measured direct sequential mean when comparable evidence is available.'
            : ' Speedup and efficiency use the measured one-worker pool baseline when comparable evidence is available.'}
        </p>
      </section>
    </>
  );
}

/**
 * Display the worker drilldown for one retained experiment.
 *
 * @param props - Inputs for this view or operation.
 * @param props.id - Stable identifier of the selected or retained entity.
 * @param props.history - Retained benchmark history state and its navigation actions.
 * @param props.nameDataset - Resolves the display label for a retained dataset.
 * @param props.selected - Current selection held by the owning feature.
 * @param props.select - Callback that selects a retained record or configuration for inspection.
 * @returns The rendered view for the current inputs.
 */
export default function AllWorkerResults({
  id,
  history,
  nameDataset,
  selected,
  select,
}: {
  readonly id: string | null;
  readonly history: ReturnType<typeof useHistory>;
  readonly nameDataset: (id: string) => string;
  readonly selected: number;
  readonly select: (count: number) => void;
}) {
  const detail = id && history.detail?.job.id === id ? history.detail : null;
  return (
    <div className="stack worker-results">
      <a
        className="worker-results-link"
        href={id ? comparisonHref(id) : '#compare'}
      >
        ← Back to Compare
      </a>
      {!id && (
        <p className="notice">
          Choose a saved benchmark from Compare to view its worker results.
        </p>
      )}
      {id && history.detailError && (
        <p className="request-error">
          {history.detailError}{' '}
          <button type="button" onClick={history.reload}>
            Retry evidence
          </button>
        </p>
      )}
      {id && !detail && !history.detailError && (
        <output>Loading experiment evidence…</output>
      )}
      {detail && !history.detailError && (
        <>
          <EvidenceHeader
            detail={detail}
            datasetName={nameDataset(detail.job.request.dataset_id)}
          />
          {detail.job.request.tiny && (
            <p className="notice">
              Quick test. Use these results to check functionality. Timings are
              unsuitable for performance comparisons.
            </p>
          )}
          {detail.job.state !== 'COMPLETED' && (
            <p className="notice">
              This benchmark ended {detail.job.state.toLowerCase()}. Only
              available measurements are shown.
            </p>
          )}
          {detail.result ? (
            <FullComparison
              key={detail.job.id}
              detail={detail}
              selected={selected}
              select={select}
            />
          ) : (
            <p className="notice">Saved benchmark evidence is unavailable.</p>
          )}
          <OutputVerification detail={detail} />
        </>
      )}
    </div>
  );
}
