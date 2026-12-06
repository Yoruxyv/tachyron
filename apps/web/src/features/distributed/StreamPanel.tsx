import { useEffect, useRef, useState } from 'react';
import {
  getStreamDiagnostics,
  type DistributedSummary,
} from '@/api/distributed';
import type { StreamDiagnostics } from '@/api/streamDiagnostics';

const display = (value: number | null | undefined) =>
  value?.toLocaleString() ?? 'Unavailable';

function Transport({
  snapshot,
  lost,
}: {
  readonly snapshot: DistributedSummary;
  readonly lost: boolean;
}) {
  const values = snapshot.broker;
  const state = lost && values ? 'stale' : snapshot.brokerStatus;
  const counts = snapshot.streamCounts;
  const readingRows = [
    ['Retained', values?.retained],
    ['Retained bytes', values?.retained_bytes],
    ['Pending', values?.pending],
    ['Awaiting ACK', values?.ack_pending],
    ['Unacknowledged redelivered records', values?.redelivered_pending],
    ['ACK floor sequence', values?.ack_floor],
    ['Exhaustion advisories', values?.exhausted_advisories],
    ['Decoded deliveries observed', counts?.deliveries],
    ['Repeated logical IDs observed', counts?.repeated_logical_ids],
    [
      'First ingress confirmations in this observer',
      counts?.first_confirmations,
    ],
  ] as const;
  return (
    <>
      <p>
        Broker {state}
        {snapshot.brokerSampledAt === null
          ? ''
          : ` · sampled ${new Date(snapshot.brokerSampledAt * 1000).toLocaleTimeString()}`}
        .
      </p>
      <dl className="distributed-stats">
        {readingRows.map(([label, value]) => (
          <div key={label}>
            <dt>{label}</dt>
            <dd>{display(value)}</dd>
          </div>
        ))}
      </dl>
      {values?.limit_records != null && (
        <p>
          DiscardNew limits: {display(values.limit_records)} records or{' '}
          {display(values.limit_bytes)} bytes. MaxAckPending{' '}
          {display(values.limit_ack_pending)} · up to{' '}
          {display(values.limit_deliveries)} deliveries per record.
        </p>
      )}
      <p>
        The ACK floor describes broker progress. Cassandra terminal outcomes are
        shown separately.
      </p>
    </>
  );
}

function Backlog({ audit }: { readonly audit: DistributedSummary['backlog'] }) {
  const instant = audit?.wall;
  const history = instant != null;
  const title = audit?.status ?? 'unavailable';
  const coverage = [
    ['Broker records scanned', audit?.brokerRecords],
    ['Distinct logical IDs', audit?.distinctIds],
    ['Known pending', audit?.knownPending],
    ['Unknown IDs', audit?.unknown],
    ['Conflicting IDs', audit?.conflicts],
    ['Malformed records', audit?.invalidRecords],
    ['Repeated retained payload records', audit?.duplicateRecords],
  ] as const;
  return (
    <section aria-label="Retained logical backlog">
      <h3>Retained logical backlog</h3>
      <p>
        Logical backlog {display(audit?.total)} ·{' '}
        {history ? 'historical audit, ' : 'audit '}
        {title}.
      </p>
      {history && (
        <>
          <p>
            Sequences {display(audit?.firstSequence)} through{' '}
            {display(audit?.watermark)} ·{' '}
            {new Date(instant * 1000).toLocaleString()}.
          </p>
          <dl className="distributed-stats">
            {coverage.map(([label, value]) => (
              <div key={label}>
                <dt>{label}</dt>
                <dd>{display(value)}</dd>
              </div>
            ))}
          </dl>
        </>
      )}
    </section>
  );
}

const statuses: Readonly<Record<string, string>> = {
  offered: 'Offer received',
  accepted: 'Ingress accepted',
  rejected: 'Offer refused',
  indeterminate: 'Acceptance indeterminate',
  capacity_refused: 'Broker capacity refusal',
  producer_busy: 'Producer busy',
  identity_conflict: 'Staged identity conflict',
  delivered: 'Delivery received',
  acknowledged: 'ACK confirmed',
  ack_indeterminate: 'ACK unconfirmed',
  identity_conflict_retained: 'Identity conflict retained',
  invalid_event_retained: 'Malformed record retained',
  unresolved_retained: 'Unresolved delivery retained',
  capacity_deferred: 'Coordinator capacity deferred',
  processing_indeterminate: 'Processing outcome indeterminate',
};

function ActivityTable({ activity }: { readonly activity: StreamDiagnostics }) {
  if (!activity.records.length)
    return <p>No stream activity captured by this observer.</p>;
  return (
    <section
      aria-label="Stream activity observations"
      className="distributed-table"
    >
      <table>
        <thead>
          <tr>
            <th>Observation</th>
            <th>Broker record</th>
            <th>Logical event</th>
          </tr>
        </thead>
        <tbody>
          {activity.records
            .slice()
            .reverse()
            .map((row, index) => (
              <tr key={`${row.seconds}/${index}`}>
                <th scope="row">
                  {statuses[row.status] ?? 'Unknown observation'}
                  {row.kind === 'offer' && (
                    <small>
                      {row.replay ? 'Replay requested' : 'Offer requested'}
                      {row.first ? ' · first durable confirmation' : ''}
                    </small>
                  )}
                  {row.kind === 'delivery' && row.deliveries > 1 && (
                    <small>Broker redelivery {row.deliveries}</small>
                  )}
                  {row.kind === 'delivery' && row.terminal && (
                    <small>
                      Verified terminal {row.terminal} · attempt {row.attempt}
                    </small>
                  )}
                </th>
                <td>{display(row.sequence)}</td>
                <td>
                  {row.event ?? 'Unavailable'}
                  {row.generation === null
                    ? ''
                    : ` · generation ${row.generation}`}
                </td>
              </tr>
            ))}
        </tbody>
      </table>
    </section>
  );
}

function StreamActivity({
  activity,
}: {
  readonly activity: StreamDiagnostics;
}) {
  if (!activity.records.length)
    return <p>No stream activity captured by this observer.</p>;
  return (
    <>
      <ul
        className="diagnostic-timeline"
        aria-label="Latest stream observations"
      >
        {activity.records
          .slice(-6)
          .reverse()
          .map((row, index) => (
            <li key={`${row.seconds}/${index}`}>
              <span className="mono">{row.seconds.toFixed(2)} s</span>
              <span>
                <strong>{statuses[row.status] ?? 'Unknown observation'}</strong>
                <small>
                  {row.kind === 'offer' && row.replay
                    ? 'Replay requested · '
                    : ''}
                  Broker record {display(row.sequence)}
                </small>
              </span>
            </li>
          ))}
      </ul>
      <details>
        <summary>Stream records, logical IDs and terminal evidence</summary>
        <ActivityTable activity={activity} />
      </details>
    </>
  );
}

/** Separate cached transport health, paused audit and on-demand activity. */
export function StreamPanel({
  snapshot,
  token,
  lost,
}: {
  readonly snapshot: DistributedSummary;
  readonly token: string;
  readonly lost: boolean;
}) {
  const owner = useRef<AbortController | null>(null);
  const [activity, setActivity] = useState<StreamDiagnostics>();
  const [message, setMessage] = useState('');
  const [busy, setBusy] = useState(false);
  useEffect(() => () => owner.current?.abort(), []);
  const load = async () => {
    const request = new AbortController();
    owner.current = request;
    setBusy(true);
    setMessage('');
    try {
      const result = await getStreamDiagnostics(token, request.signal);
      if (!request.signal.aborted) setActivity(result);
    } catch {
      if (!request.signal.aborted) setMessage('Stream activity unavailable.');
    } finally {
      if (!request.signal.aborted) setBusy(false);
    }
  };
  const current =
    activity?.scope === snapshot.scope &&
    activity.deployment !== null &&
    activity.deployment === snapshot.streamDeployment;
  return (
    <section className="card distributed-panel">
      <h2>Stream transport</h2>
      <Transport snapshot={snapshot} lost={lost} />
      <Backlog audit={snapshot.backlog} />
      <h3>Recent stream activity</h3>
      <button type="button" disabled={busy || lost} onClick={() => void load()}>
        {activity ? 'Refresh stream activity' : 'Load stream activity'}
      </button>
      {message && <output>{message}</output>}
      {activity && !current && (
        <p>Activity unavailable for the current deployment and observer.</p>
      )}
      {activity && current && (
        <>
          <p>
            {lost || message ? 'Historical snapshot' : 'Observer snapshot'} at{' '}
            {new Date(activity.capturedAt * 1000).toLocaleTimeString()} ·{' '}
            {activity.omitted} earlier records outside this view.
          </p>
          <StreamActivity activity={activity} />
        </>
      )}
    </section>
  );
}
