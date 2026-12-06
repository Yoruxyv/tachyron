import { useEffect, useRef, useState } from 'react';
import { getRecovery, type DistributedSummary } from '@/api/distributed';
import type { RecoveryObservation } from '@/api/recovery';

const reasons: Readonly<Record<string, string>> = {
  claimed: 'Assigned',
  lease_renewed: 'Lease renewed',
  lease_expired: 'Lease expired',
  coordinator_recovery: 'Recovered previous owner',
  operator_cancelled: 'Batch cancellation',
  recovered_cancellation: 'Recovered cancellation',
  invalid_input: 'Invalid input',
  succeeded: 'Result committed',
  image_failed: 'Image failed',
  worker_failed: 'Worker reported failure',
  resource_limit: 'Worker resource limit',
  cancelled: 'Worker reported cancellation',
};

function TransitionRow({
  row,
}: {
  readonly row: RecoveryObservation['transitions'][number];
}) {
  const reason =
    row.reason === 'claimed' && row.attempt > 1
      ? 'Reassigned'
      : (reasons[row.reason] ?? 'Confirmed ledger change');
  return (
    <tr>
      <td>
        {reason}
        <small>
          {row.before} → {row.after}
        </small>
      </td>
      <td>
        {row.revision} · attempt {row.attempt}
      </td>
      <th scope="row">
        <code>{row.workload}</code> / {row.ordinal}
      </th>
      <td>
        {row.worker || 'Unassigned'}
        {row.incarnation && (
          <small>
            Incarnation <code>{row.incarnation}</code>
          </small>
        )}
        <small>
          Acting boot <code>{row.boot}</code>
        </small>
        {row.previousBoot && row.previousBoot !== row.boot && (
          <small>
            Previous owner boot <code>{row.previousBoot}</code>
          </small>
        )}
        {row.lease > 0 && (
          <small>
            Recorded lease until {new Date(row.lease).toISOString()}
          </small>
        )}
      </td>
    </tr>
  );
}

function Timeline({
  observation,
  selected,
}: {
  readonly observation: RecoveryObservation;
  readonly selected: string;
}) {
  const history = observation.transitions.filter(
    (row) => !selected || row.id === selected,
  );
  const refusals = observation.refusals.filter(
    (row) => !selected || row.id === selected,
  );
  const transitions = history.slice(-32).reverse();
  const rows = observation.rows.filter(
    (row) => !selected || row.id === selected,
  );
  return (
    <>
      {rows.length > 0 && (
        <details>
          <summary>Ledger rows at capture ({rows.length})</summary>
          <ul>
            {rows.map((row) => (
              <li key={row.id}>
                <code>{row.workload}</code> / {row.ordinal} · {row.state} ·
                revision {row.revision} · attempt {row.attempt}
                {row.ownerBoot && (
                  <>
                    {' '}
                    · owner boot <code>{row.ownerBoot}</code>
                  </>
                )}
              </li>
            ))}
          </ul>
        </details>
      )}
      {transitions.length ? (
        <>
          <p className="distributed-topology-scroll">
            Scroll the table for task and owner identities.
          </p>
          <section
            className="distributed-table"
            aria-label="Confirmed task transitions"
          >
            <table>
              <thead>
                <tr>
                  <th>Transition</th>
                  <th>Revision</th>
                  <th>Task</th>
                  <th>Owner evidence</th>
                </tr>
              </thead>
              <tbody>
                {transitions.map((row) => (
                  <TransitionRow key={`${row.id}/${row.revision}`} row={row} />
                ))}
              </tbody>
            </table>
          </section>
        </>
      ) : (
        <p>No confirmed transitions in this window.</p>
      )}
      {history.length > transitions.length && (
        <p>
          Showing the latest {transitions.length} of {history.length} matching
          revisions.
        </p>
      )}
      {refusals.length > 0 && (
        <section aria-label="Rejected stale-owner uploads">
          <h3>Rejected stale-owner uploads</h3>
          <ul>
            {refusals.map((row, index) => (
              <li key={`${row.id}/${row.seconds}/${index}`}>
                <code>{row.workload}</code> / {row.ordinal} · {row.worker}{' '}
                attempt {row.attempt} refused (FAILED_PRECONDITION). Ledger
                revision {row.revision}, attempt {row.currentAttempt} at
                refusal.
              </li>
            ))}
          </ul>
        </section>
      )}
    </>
  );
}

function RecoveryTimeline({
  observation,
}: {
  readonly observation: RecoveryObservation;
}) {
  const [selected, setSelected] = useState('');
  const tasks = new Set(
    [
      ...observation.rows,
      ...observation.transitions,
      ...observation.refusals,
    ].map((row) => row.id),
  );
  return (
    <>
      <p>
        Ledger at capture: {observation.ledger}. The window begins with this
        observer process. Earlier revisions may be missing.
      </p>
      {observation.capturedAt !== null && (
        <p>
          Captured {new Date(observation.capturedAt * 1000).toLocaleString()}.
        </p>
      )}
      {(observation.omitted > 0 || observation.refusalsOmitted > 0) && (
        <p>
          Outside this view: {observation.omitted} transitions and{' '}
          {observation.refusalsOmitted} refusals.
        </p>
      )}
      <label>
        <span>Task history</span>
        <select
          value={tasks.has(selected) ? selected : ''}
          onChange={(event) => setSelected(event.currentTarget.value)}
        >
          <option value="">All observed tasks</option>
          {[...tasks].map((task) => (
            <option key={task}>{task}</option>
          ))}
        </select>
      </label>
      <Timeline
        observation={observation}
        selected={tasks.has(selected) ? selected : ''}
      />
    </>
  );
}

/** Read fenced task evidence only when the operator requests it. */
export function RecoveryPanel({
  snapshot,
  token,
  lost,
}: {
  readonly snapshot: DistributedSummary;
  readonly token: string;
  readonly lost: boolean;
}) {
  const request = useRef<AbortController | null>(null);
  const [busy, setBusy] = useState(false);
  const [failed, setFailed] = useState(false);
  const [observation, setObservation] = useState<RecoveryObservation>();
  useEffect(() => () => request.current?.abort(), []);
  const load = async () => {
    const controller = new AbortController();
    request.current = controller;
    setBusy(true);
    setFailed(false);
    try {
      const result = await getRecovery(token, controller.signal);
      if (!controller.signal.aborted) setObservation(result);
    } catch {
      if (!controller.signal.aborted) setFailed(true);
    } finally {
      if (!controller.signal.aborted) setBusy(false);
    }
  };
  const matches =
    observation?.scope === snapshot.scope &&
    observation.profile === snapshot.mode;
  return (
    <section className="card distributed-panel">
      <h2>Task ownership and recovery</h2>
      <p>
        Worker contact age and lease expiry are separate observations. A
        committed result reference can be inspected through the verified
        download.
      </p>
      <button type="button" disabled={busy || lost} onClick={() => void load()}>
        {observation
          ? 'Refresh recovery observations'
          : 'Load recovery observations'}
      </button>
      {busy && <output>Loading recovery observations…</output>}
      {failed && <output>Recovery observations unavailable.</output>}
      {observation && !matches && (
        <p>
          Previous observer window is historical. Refresh for the current
          observer.
        </p>
      )}
      {observation && matches && !observation.deployment && (
        <p>Recovery unavailable because deployment identity is unbound.</p>
      )}
      {observation && matches && observation.deployment && (
        <>
          {(lost || failed) && (
            <p>Historical snapshot from the last successful read.</p>
          )}
          <RecoveryTimeline key={observation.scope} observation={observation} />
        </>
      )}
    </section>
  );
}
