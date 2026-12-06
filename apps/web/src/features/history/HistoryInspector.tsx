import { useId } from 'react';

import { operationLabels, type HistoryDetail } from '@/api/contracts';
import { comparisonHref } from '@/components/useNavigation';

import {
  inspectedCount,
  measuredCounts,
} from '@/features/benchmarks/results/chartData';
import { metric, timestamp } from '@/lib/format';

/**
 * Display the selected retained experiment's details and available results.
 *
 * @param props - Inputs for this view or operation.
 * @param props.detail - Retained detail for the selected benchmark, when available.
 * @param props.datasetName - Catalog name for the selected dataset, when available.
 * @param props.selected - Current selection held by the owning feature.
 * @returns The rendered view for the current inputs.
 */
export default function HistoryInspector({
  detail,
  datasetName,
  selected: preferred,
}: {
  readonly detail: HistoryDetail | null;
  readonly datasetName: string | undefined;
  readonly selected: number;
}) {
  const counts = measuredCounts(detail?.result?.summaries ?? []);
  const selected = inspectedCount(counts, preferred);
  const summary =
    detail?.job.state === 'COMPLETED' &&
    detail.result?.experiment.status === 'success'
      ? detail.result.summaries.find(
          (item) => item.workers === selected && item.complete,
        )
      : undefined;
  const heading = useId();
  return (
    <section className="card history-inspector" aria-labelledby={heading}>
      <div className="panel-heading">
        <div>
          <h2 id={heading}>Selected run</h2>
          <p>Persisted evidence for one comparison</p>
        </div>
        {detail && (
          <span className={`state ${detail.job.state.toLowerCase()}`}>
            {detail.job.state}
          </span>
        )}
      </div>
      {detail ? (
        <>
          <p className="fine-print">
            Inspecting {selected === 0 ? 'Sequential' : `${selected} workers`} ·
            full scaling evidence below
          </p>
          <dl className="inspector-metrics">
            <div className="inspector-dataset">
              <dt>Dataset</dt>
              <dd>
                {datasetName &&
                  datasetName !== detail.job.request.dataset_id && (
                    <strong>{datasetName}</strong>
                  )}
                <code>{detail.job.request.dataset_id}</code>
              </dd>
            </div>
            {[
              ['Accepted', timestamp(detail.job.created_at)],
              ['Operation', operationLabels[detail.job.request.operation]],
              [
                'Output',
                `${detail.job.request.width} × ${detail.job.request.height} px`,
              ],
              ['Time mean', metric(summary?.elapsed?.mean, ' s')],
              ['Speedup', metric(summary?.speedup, '×')],
              [
                'CPU (% of one core)',
                metric(summary?.cpu_mean_core_percent, '%'),
              ],
              ['Peak RSS', metric(summary?.rss_peak_mib, ' MiB')],
              ['Measured runs', metric(summary?.measured_count)],
            ].map(([label, value]) => (
              <div key={label}>
                <dt>{label}</dt>
                <dd>{value}</dd>
              </div>
            ))}
          </dl>
          {detail.job.request.tiny && (
            <p className="fine-print">
              Quick test · timings unsuitable for performance comparisons.
            </p>
          )}
          <div className="standalone-record-actions">
            <a
              className="standalone-evidence-link"
              href={comparisonHref(detail.job.id)}
            >
              Compare this run
            </a>
            <a
              href={`/api/benchmarks/${encodeURIComponent(detail.job.id)}`}
              target="_blank"
              rel="noreferrer"
            >
              Open raw API evidence JSON ↗
            </a>
          </div>
          <details className="standalone-disclosure evidence-identifiers">
            <summary className="disclosure-summary">Full run identity</summary>
            <p>
              <code>{detail.job.id}</code>
            </p>
          </details>
        </>
      ) : (
        <p className="empty">
          Select a saved experiment to inspect its evidence.
        </p>
      )}
    </section>
  );
}
