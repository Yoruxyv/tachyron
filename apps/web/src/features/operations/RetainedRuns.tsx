import { useEffect, useRef, useState } from 'react';

import { getRetainedOperations } from '@/api/operations';
import Select from '@/components/Select';

type Run = Awaited<ReturnType<typeof getRetainedOperations>>[number];

/** Discover live snapshots on demand without changing the current attachment. */
export default function RetainedRuns({
  current,
  onAttach,
  onDetach,
  describe,
}: {
  readonly current: string | null;
  readonly onAttach: (id: string) => void;
  readonly onDetach: () => void;
  readonly describe: (run: Run) => string;
}) {
  const [runs, setRuns] = useState<Run[] | null>(null);
  const [loading, setLoading] = useState(false);
  const [failed, setFailed] = useState(false);
  const request = useRef<AbortController | null>(null);
  const browseButton = useRef<HTMLButtonElement>(null);
  useEffect(() => () => request.current?.abort(), []);

  /** Refresh the in-memory list without polling or reading execution receipts. */
  async function load() {
    if (request.current) return;
    const owner = new AbortController();
    request.current = owner;
    setLoading(true);
    setFailed(false);
    try {
      const retained = await getRetainedOperations(owner.signal);
      if (!owner.signal.aborted) setRuns(retained);
    } catch {
      if (!owner.signal.aborted) {
        setRuns(null);
        setFailed(true);
      }
    } finally {
      request.current = null;
      if (!owner.signal.aborted) setLoading(false);
    }
  }

  return (
    <div className="stack monitor-retained">
      <div className="monitor-retained-actions">
        <button
          ref={browseButton}
          type="button"
          onClick={() => void load()}
          disabled={loading}
        >
          {runs === null ? 'Browse retained runs' : 'Refresh retained runs'}
        </button>
        {current && (
          <button
            type="button"
            disabled={loading}
            onClick={() => {
              browseButton.current?.focus();
              onDetach();
            }}
          >
            Detach
          </button>
        )}
        {loading && <output>Loading retained runs…</output>}
      </div>
      {failed && <output>Could not load retained runs. Try again.</output>}
      {runs?.length === 0 && <output>No retained live snapshots.</output>}
      {runs && runs.length > 0 && (
        <Select
          label="Retained operational run"
          placeholder="Choose a retained run"
          value={current ?? ''}
          options={runs.map((run) => ({
            value: run.run_id,
            label: describe(run),
          }))}
          onChange={onAttach}
          disabled={loading}
        />
      )}
      <p className="monitor-note">
        Live snapshots can expire or disappear on restart. Use the local CLI to
        inspect execution receipts saved on disk.
      </p>
    </div>
  );
}
