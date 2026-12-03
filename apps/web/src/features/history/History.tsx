import { useState } from 'react';

import { workers, type HistoryItem } from '@/api/contracts';
import Select from '@/components/Select';

import { timestamp } from '@/lib/format';
import RecentExperiments from './RecentExperiments';

/** Retained history, current selection, and paging or navigation controls. */
interface Props {
  readonly items: readonly HistoryItem[];
  readonly selectedId: string;
  readonly select: (id: string) => void;
  readonly loading: boolean;
  readonly initialLoading: boolean;
  readonly offset: number;
  readonly setOffset: (offset: number) => void;
  readonly compact?: boolean;
  readonly worker?: number;
  readonly error: string;
  readonly retry: () => void;
}
/**
 * Render the experiment list and the currently inspected record.
 *
 * @param props - Inputs for this view or operation.
 * @param props.items - Available records or rows ordered for the currently displayed page.
 * @param props.selectedId - Identifier of the currently selected record.
 * @param props.select - Callback that selects a retained record or configuration for inspection.
 * @param props.loading - Whether the owner is still loading data for the view.
 * @param props.initialLoading - Whether the initial list request has yet to settle.
 * @param props.offset - Number of retained records to skip.
 * @param props.setOffset - Action that updates offset.
 * @param props.compact - Whether to use the compact control or result treatment.
 * @param props.worker - Observed worker record used for identity or display.
 * @param props.error - Caught request, validation, or rendering failure.
 * @param props.retry - Action for retrying the current request.
 * @returns The rendered view for the current inputs.
 */
export default function History({
  items,
  selectedId,
  select,
  loading,
  initialLoading,
  offset,
  setOffset,
  compact = false,
  worker = 4,
  error,
  retry,
}: Props) {
  const [search, setSearch] = useState('');
  const [state, setState] = useState('all');
  const filtered = items.filter(
    ({ job }) =>
      `${job.id} ${job.request.dataset_id}`
        .toLowerCase()
        .includes(search.toLowerCase()) &&
      (state === 'all' || job.state === state),
  );
  const shown = compact ? filtered.slice(0, 5) : filtered;
  return (
    <section
      className={`card history-card${compact ? ' compact' : ''}`}
      aria-labelledby="history-heading"
    >
      <div className="panel-heading">
        <div>
          <h2 id="history-heading">
            {compact ? 'Recent experiments' : 'Recorded experiments'}
          </h2>
          <p>
            {compact
              ? `Saved comparisons · showing ${worker}-worker results`
              : 'Persisted on the local API · newest first'}
          </p>
        </div>
        {compact && <a href="#history">View all ↗</a>}
      </div>
      {!compact && (
        <div className="history-filters">
          <label>
            <span>Search runs</span>
            <input
              id="history-search"
              type="search"
              value={search}
              onChange={(event) => setSearch(event.target.value)}
              placeholder="Dataset or job ID"
            />
          </label>
          <div className="form-field">
            <label htmlFor="history-state">Status</label>
            <Select
              id="history-state"
              label="Status"
              value={state}
              onChange={setState}
              options={[
                { value: 'all', label: 'All terminal states' },
                { value: 'COMPLETED', label: 'Completed' },
                { value: 'FAILED', label: 'Failed' },
                { value: 'CANCELLED', label: 'Cancelled' },
              ]}
            />
          </div>
        </div>
      )}
      {error && (
        <p className="request-error">
          {error}{' '}
          <button type="button" onClick={retry} disabled={loading}>
            Retry history
          </button>
        </p>
      )}
      {initialLoading ? (
        <output className="empty">Loading saved experiments…</output>
      ) : (
        <>
          {compact && shown.length > 0 && (
            <RecentExperiments
              items={shown}
              worker={worker}
              selectedId={selectedId}
              select={select}
            />
          )}
          {!compact && (
            <div className="history-records">
              <div className="history-record-head" aria-hidden="true">
                <span>Run</span>
                <span>Operation / accepted</span>
                <span>Workers</span>
                <span>Status</span>
              </div>
              {shown.map(({ job }) => (
                <button
                  className="history-record"
                  type="button"
                  key={job.id}
                  aria-pressed={selectedId === job.id}
                  onClick={() => select(job.id)}
                >
                  <span>
                    <strong>{job.request.dataset_id}</strong>
                    <small className="mono">{job.id.slice(0, 8)}</small>
                  </span>
                  <span>
                    <strong>Resize + grayscale</strong>
                    <small>
                      {job.input_count} images · {timestamp(job.created_at)}
                    </small>
                  </span>
                  <span className="history-worker-counts mono">
                    {job.request.include_sequential && 'Sequential + '}
                    {(job.request.worker_counts ?? workers).join('/')}W
                  </span>
                  <span className={`state ${job.state.toLowerCase()}`}>
                    {job.state}
                  </span>
                </button>
              ))}
            </div>
          )}
          {shown.length === 0 && !error && (
            <p className="empty">
              {items.length
                ? 'No matching records on this page.'
                : 'No benchmark runs yet. Start an experiment to save measured results here.'}
            </p>
          )}
        </>
      )}
      {!compact && (
        <div className="pagination">
          <button
            type="button"
            disabled={loading || offset === 0}
            onClick={() => setOffset(Math.max(0, offset - 20))}
          >
            Previous page
          </button>
          <span>Page {offset / 20 + 1}</span>
          <button
            type="button"
            disabled={loading || items.length < 20 || offset >= 100000}
            onClick={() => setOffset(offset + 20)}
          >
            Next page
          </button>
          <p className="fine-print">
            Search and status filters apply to this page.
          </p>
        </div>
      )}
    </section>
  );
}
