import { operationLabels, type HistoryItem } from '@/api/contracts';

import { metric } from '@/lib/format';

/**
 * Show the current page of retained experiments with selection actions.
 *
 * @param props - Inputs for this view or operation.
 * @param props.items - Available records or rows ordered for the currently displayed page.
 * @param props.nameDataset - Resolves the display label for a retained dataset.
 * @param props.worker - Observed worker record used for identity or display.
 * @param props.selectedId - Identifier of the currently selected record.
 * @param props.select - Callback that selects a retained record or configuration for inspection.
 * @returns The rendered view for the current inputs.
 */
export default function RecentExperiments({
  items,
  nameDataset,
  worker,
  selectedId,
  select,
}: {
  readonly items: readonly HistoryItem[];
  readonly nameDataset: (id: string) => string;
  readonly worker: number;
  readonly selectedId: string;
  readonly select: (id: string) => void;
}) {
  return (
    <div className="recent-scroller">
      <table className="recent-table">
        <caption className="sr-only">
          Saved experiments. Time and speedup show{' '}
          {worker === 0 ? 'sequential' : `${worker}-worker`} measurements from
          each saved comparison when available.
        </caption>
        <thead>
          <tr>
            {['Run', 'Operation', 'Workers', 'Time', 'Speedup', 'Status'].map(
              (title) => (
                <th scope="col" key={title}>
                  {title}
                </th>
              ),
            )}
          </tr>
        </thead>
        <tbody>
          {items.map(({ job, summaries }) => {
            const summary =
              job.state === 'COMPLETED'
                ? summaries?.find(
                    (item) => item.workers === worker && item.complete,
                  )
                : undefined;
            return (
              <tr key={job.id} data-selected={selectedId === job.id}>
                <td className="recent-name">
                  <button
                    type="button"
                    onClick={() => select(job.id)}
                    aria-pressed={selectedId === job.id}
                    title={job.id}
                  >
                    {nameDataset(job.request.dataset_id)}
                    <small>{job.id.slice(0, 8)}</small>
                  </button>
                </td>
                <td>{operationLabels[job.request.operation]}</td>
                <td className="mono">{worker === 0 ? 'Sequential' : worker}</td>
                <td className="mono">
                  {metric(summary?.elapsed?.mean, 's', 1)}
                </td>
                <td className="mono">{metric(summary?.speedup, '×', 2, 2)}</td>
                <td>
                  <span className={`recent-status ${job.state.toLowerCase()}`}>
                    {job.state.toLowerCase()}
                  </span>
                </td>
              </tr>
            );
          })}
        </tbody>
      </table>
    </div>
  );
}
