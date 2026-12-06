import type { DistributedSummary as Snapshot } from '@/api/distributed';
import { diagnosticHref } from '@/components/distributedNavigation';

import { measured } from './formatMeasurement';

export function EvidenceScope({
  snapshot,
  lost,
  lock,
}: {
  readonly snapshot: Snapshot;
  readonly lost: boolean;
  readonly lock: () => void;
}) {
  const ledger =
    lost && snapshot.ledgerStatus === 'observed'
      ? 'stale'
      : snapshot.ledgerStatus;
  return (
    <section className="diagnostic-scope" aria-label="Evidence scope">
      <div>
        <p>
          <strong>
            {snapshot.mode === 'batch' ? 'Finite batch' : 'Continuous stream'}
          </strong>{' '}
          · {snapshot.state}
        </p>
        <p className="diagnostic-context">
          Ledger {ledger} ·{' '}
          {snapshot.coverage === 'partial'
            ? 'Partial observation window'
            : 'Configured batch roster'}
          {snapshot.age !== null && (
            <> · {measured(snapshot.age, ' s')} old at capture</>
          )}
        </p>
      </div>
      <button type="button" onClick={lock}>
        Lock distributed workspace
      </button>
      <details className="distributed-evidence-id">
        <summary>Evidence identity and capture time</summary>
        <dl className="distributed-stats">
          <div>
            <dt>Deployment</dt>
            <dd>
              <code>
                {snapshot.deployment ??
                  snapshot.streamDeployment ??
                  'Unavailable'}
              </code>
            </dd>
          </div>
          <div>
            <dt>Coordinator observer clock</dt>
            <dd>
              <code>{snapshot.scope}</code>
            </dd>
          </div>
          <div>
            <dt>Captured</dt>
            <dd>
              {snapshot.capturedAt === null
                ? 'Unavailable'
                : new Date(snapshot.capturedAt * 1000).toLocaleString()}
            </dd>
          </div>
        </dl>
      </details>
    </section>
  );
}

export function WorkloadOverview({
  snapshot,
}: {
  readonly snapshot: Snapshot;
}) {
  const counts = snapshot.states;
  const outcomes = counts
    ? (counts.image_failed ?? 0) +
      (counts.exhausted ?? 0) +
      (counts.cancelled ?? 0)
    : null;
  const metrics = [
    ['Committed successes', counts ? (counts.succeeded ?? 0) : null],
    ['Queued', counts ? (counts.queued ?? 0) : null],
    ['Active', counts ? (counts.active ?? 0) : null],
    ['Failed, exhausted or cancelled', outcomes],
    ['Attempts', snapshot.attempts],
    ['Retries', snapshot.retries],
  ] as const;
  return (
    <section className="card distributed-panel workload-overview">
      <div>
        <h2>Workload outcomes</h2>
        <p>
          {snapshot.mode === 'stream'
            ? 'Cassandra outcomes within the retained observation window.'
            : 'Cassandra outcomes for the configured batch roster.'}
        </p>
        <dl className="distributed-stats">
          {metrics.map(([label, value]) => (
            <div key={label}>
              <dt>{label}</dt>
              <dd>{measured(value)}</dd>
            </div>
          ))}
        </dl>
      </div>
      <aside aria-label="Related diagnostics">
        <h3>Investigate</h3>
        <ul>
          {snapshot.mode === 'stream' && (
            <li>
              <a href={diagnosticHref('stream')}>
                Open consumer and event controls
              </a>
            </li>
          )}
          <li>
            <a href={diagnosticHref('infrastructure')}>Inspect deployment</a>
          </li>
          <li>
            <a href={diagnosticHref('recovery')}>Review task recovery</a>
          </li>
        </ul>
      </aside>
    </section>
  );
}
