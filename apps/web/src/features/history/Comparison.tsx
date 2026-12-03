import type { ReactNode } from 'react';

import Select from '@/components/Select';

import Results from '@/features/benchmarks/results/Results';
import HistoryInspector from './HistoryInspector';
import type { useHistory } from './hooks/useHistory';

/** Selected experiment evidence and actions for the comparison view. */
interface Props {
  readonly history: ReturnType<typeof useHistory>;
  readonly selected: number;
  readonly select: (workers: number) => void;
  readonly children: ReactNode;
  readonly historyView?: boolean;
}

/**
 * Render a retained comparison or its appropriate loading and error state.
 *
 * @param props - Inputs for this view or operation.
 * @param props.history - Retained benchmark history state and its navigation actions.
 * @param props.selected - Current selection held by the owning feature.
 * @param props.select - Callback that selects a retained record or configuration for inspection.
 * @param props.children - Content to render inside this view or boundary.
 * @param props.historyView - Whether the active navigation destination is History.
 * @returns The rendered view for the current inputs.
 */
export default function Comparison({
  history,
  selected,
  select,
  children,
  historyView = false,
}: Props) {
  return (
    <>
      <div className="history-toolbar">
        <div className="form-field">
          <label htmlFor="saved-comparison">Saved comparison</label>
          <Select
            id="saved-comparison"
            label="Saved comparison"
            value={history.selectedId}
            placeholder="Choose an experiment"
            disabled={history.items.length === 0}
            onChange={history.select}
            options={history.items.map(({ job }) => ({
              value: job.id,
              label:
                job.request.dataset_id +
                ' · ' +
                job.id.slice(0, 8) +
                ' · ' +
                job.state,
            }))}
          />
        </div>
        <button
          type="button"
          onClick={history.reload}
          disabled={history.loading}
        >
          Refresh history
        </button>
      </div>
      {history.error && !historyView && (
        <p className="request-error">
          {history.error}{' '}
          <button type="button" onClick={history.reload}>
            Retry history
          </button>
        </p>
      )}
      {history.detailError && history.detailError !== history.error && (
        <p className="request-error">
          {history.detailError}{' '}
          <button type="button" onClick={history.reload}>
            Retry evidence
          </button>
        </p>
      )}
      {history.detailLoading && !history.detail && !history.detailError && (
        <output>Loading experiment evidence…</output>
      )}
      {historyView ? (
        <div className="history-screen">
          {children}
          <HistoryInspector detail={history.detail} selected={selected} />
        </div>
      ) : null}
      <Results detail={history.detail} selected={selected} select={select} />
      {!historyView && history.detail && (
        <a
          href={`/api/benchmarks/${encodeURIComponent(history.detail.job.id)}`}
          target="_blank"
          rel="noreferrer"
        >
          Open raw API evidence JSON ↗
        </a>
      )}
    </>
  );
}
