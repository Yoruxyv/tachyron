import { useId, useState } from 'react';

import { workers, type HistoryItem } from '@/api/contracts';
import Select from '@/components/Select';

import { timestamp } from '@/lib/format';
import RecentExperiments from './RecentExperiments';

/** Retained history, current selection, and paging or navigation controls. */
interface Props {
  readonly items: readonly HistoryItem[];
  readonly nameDataset: (id: string) => string;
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
 * @param props.nameDataset - Resolves the display label for a retained dataset.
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
  nameDataset,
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
  const heading = useId();
  const query = search.trim().toLowerCase();
  const filtered = items.filter(({ job }) => {
    const id = job.request.dataset_id;
    if (state !== 'all' && job.state !== state) return false;
    const runId = job.id.toLowerCase();
    const datasetId = id.toLowerCase();
    const name = nameDataset(id).toLowerCase();
    return (
      name.includes(query) ||
      runId.slice(0, 8).startsWith(query) ||
      runId === query ||
      datasetId === query
    );
  });
  const shown = compact ? filtered.slice(0, 5) : filtered;
  return (
    <section
      className={`card history-card${compact ? ' compact' : ''}`}
      aria-labelledby={heading}
      data-tour-target="history"
    >
      <div className="panel-heading">
        <div>
          <h2 id={heading}>
            {compact ? 'Recent experiments' : 'Recorded experiments'}
          </h2>
          <p>
            {compact
              ? `Saved comparisons · showing ${worker}-worker results`
              : 'Persisted on the local API · newest first'}
          </p>
        </div>
        {compact && <a href="#history">View all ↗</a>}
        {!compact && !error && (
          <button type="button" onClick={retry} disabled={loading}>
            Refresh history
          </button>
        )}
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
              placeholder="Search dataset name or run ID"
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
              nameDataset={nameDataset}
              worker={worker}
              selectedId={selectedId}
              select={select}
            />
          )}
          {!compact && (
            <div className="history-records">
              <div className="history-record-head" aria-hidden="true">
                <span>Dataset / run</span>
                <span>Accepted</span>
                <span>Workers</span>
                <span>Status</span>
              </div>
              {shown.map(({ job }) => {
                const id = job.request.dataset_id;
                return (
                  <button
                    className="history-record"
                    type="button"
                    key={job.id}
                    aria-pressed={selectedId === job.id}
                    onClick={() => select(job.id)}
                  >
                    <span>
                      <strong className="history-dataset-name" title={id}>
                        {nameDataset(id)}
                      </strong>
                      <small className="mono">{job.id.slice(0, 8)}</small>
                    </span>
                    <span>
                      <time dateTime={job.created_at}>
                        {timestamp(job.created_at)}
                      </time>
                      <small>{job.input_count} images</small>
                    </span>
                    <span className="history-worker-counts mono">
                      {job.request.include_sequential && (
                        <span>Sequential</span>
                      )}
                      <span>
                        {(job.request.worker_counts ?? workers).join('/')}W
                      </span>
                    </span>
                    <span className={`state ${job.state.toLowerCase()}`}>
                      {job.state}
                    </span>
                  </button>
                );
              })}
            </div>
          )}
          {shown.length === 0 && !error && (
            <output className="empty">
              {items.length
                ? 'No runs match the search and status filter on this page.'
                : 'No benchmark runs yet. Start an experiment to save measured results here.'}
            </output>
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
