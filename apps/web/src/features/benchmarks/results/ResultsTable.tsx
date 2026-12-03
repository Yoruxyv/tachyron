import type { WorkerSummary } from '@/api/contracts';
import { metric } from '@/lib/format';
import { configurationLabel } from './chartData';

/**
 * Format the count of available resource observations for the selected metric.
 *
 * @param count - Number of items or requested process workers for this configuration.
 */
const availableRuns = (count: number) =>
  `${count} ${count === 1 ? 'run' : 'runs'}`;

/**
 * Provide the tabular view of the benchmark configurations and available metrics.
 *
 * @param props - Inputs for this view or operation.
 * @param props.summaries - Server-computed measurements by configuration.
 * @param props.selected - Current selection held by the owning feature.
 * @param props.select - Callback that selects a retained record or configuration for inspection.
 * @returns The rendered view for the current inputs.
 */
export default function ResultsTable({
  summaries,
  selected,
  select,
}: {
  readonly summaries: readonly WorkerSummary[];
  readonly selected: number;
  readonly select: (count: number) => void;
}) {
  return (
    <div className="table-scroll" aria-label="Measured results table">
      <table>
        <caption className="sr-only">
          Measured metrics and spread by worker count
        </caption>
        <thead>
          <tr>
            <th scope="col">
              {summaries.some((row) => row.workers === 0)
                ? 'Execution'
                : 'Workers'}
            </th>
            <th scope="col">Runs</th>
            <th scope="col">Time mean ± SD (s)</th>
            <th scope="col">Min–max (s)</th>
            <th scope="col">Completed img/s</th>
            <th scope="col">CPU (% of 1 core)</th>
            <th scope="col">Peak RSS (MiB)</th>
            <th scope="col">Speedup / ideal</th>
            <th scope="col">Efficiency</th>
          </tr>
        </thead>
        <tbody>
          {summaries.map((summary) => (
            <tr
              key={summary.workers}
              data-selected={summary.workers === selected}
            >
              <th scope="row">
                <button
                  type="button"
                  aria-pressed={summary.workers === selected}
                  onClick={() => select(summary.workers)}
                >
                  {configurationLabel(summary.workers)}
                </button>
              </th>
              <td>
                {summary.measured_count}
                {!summary.complete && <small> · partial</small>}
              </td>
              <td>
                {metric(summary.elapsed?.mean)} ±{' '}
                {metric(summary.elapsed?.sample_stddev)}
              </td>
              <td>
                {metric(summary.elapsed?.minimum)}–
                {metric(summary.elapsed?.maximum)}
              </td>
              <td>{metric(summary.mean_throughput)}</td>
              <td>
                {metric(summary.cpu_mean_core_percent)}{' '}
                <small>({availableRuns(summary.cpu_runs_available)})</small>
              </td>
              <td>
                {metric(summary.rss_peak_mib)}{' '}
                <small>({availableRuns(summary.memory_runs_available)})</small>
              </td>
              <td>
                {metric(summary.speedup, '×')} / {summary.workers || 1}×
              </td>
              <td>{metric(summary.efficiency_percent, '%')}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}
