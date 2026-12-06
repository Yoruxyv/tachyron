import type { DistributedSummary as Snapshot } from '@/api/distributed';
import { EvidenceTable } from './EvidenceTable';
import { measured, metric, unavailable } from './formatMeasurement';

function contactAge(
  value: number | null | undefined,
  sampleAge: number | null,
) {
  return value == null || sampleAge === null ? null : value + sampleAge;
}

function currentWorker(
  snapshot: Snapshot,
  worker: Snapshot['workers'][number] | undefined,
  lost: boolean,
) {
  const contact = contactAge(worker?.age, snapshot.age);
  return (
    !lost &&
    contact !== null &&
    contact < 12 &&
    worker?.status === 'observed' &&
    snapshot.ledgerStatus === 'observed' &&
    snapshot.state === 'running'
  );
}

function normalizedRate(
  total: number | null,
  denominator: number | null,
  scale: number,
) {
  return total === null || !denominator ? null : (total * scale) / denominator;
}

function workerStatus(
  worker: Snapshot['workers'][number] | undefined,
  visible: boolean,
) {
  if (visible && worker) return worker.busy ? 'Busy' : 'Registered';
  return worker?.incarnation ? 'Stale' : unavailable;
}

export function WorkersPanel({
  snapshot,
  lost,
}: {
  readonly snapshot: Snapshot;
  readonly lost: boolean;
}) {
  return (
    <section className="card distributed-panel">
      <h2>Worker health</h2>
      <p>
        Contact age uses the coordinator clock. CPU is percent of one logical
        core.
      </p>
      <WorkerActivity snapshot={snapshot} lost={lost} />
      <details>
        <summary>Worker readings and RPC measurements</summary>
        <EvidenceTable label="Worker readings">
          <table>
            <thead>
              <tr>
                <th>Worker</th>
                <th>Session</th>
                <th>Contact age</th>
                <th>Heartbeat age</th>
                <th>Slots</th>
                <th>CPU</th>
                <th>RSS</th>
                <th>Limits</th>
                <th>Executions sampled</th>
                {snapshot.topology && <th>Successful rows shown</th>}
                <th>Mean control RPC</th>
                <th>Image bytes</th>
                <th>Goodput</th>
              </tr>
            </thead>
            <tbody>
              {snapshot.enrolled.map((id) => {
                const worker = snapshot.workers.find(
                  (item) => item.identity === id,
                );
                const contact = contactAge(worker?.age, snapshot.age);
                const visible = currentWorker(snapshot, worker, lost);
                const rpc =
                  visible && worker
                    ? normalizedRate(worker.rpcSeconds, worker.rpcs, 1000)
                    : null;
                const goodput =
                  visible && worker
                    ? normalizedRate(
                        worker?.transferBytes,
                        worker.transferSeconds,
                        1 / 1024,
                      )
                    : null;
                const heartbeat = contactAge(
                  worker?.heartbeatAge,
                  snapshot.age,
                );
                return (
                  <tr key={id}>
                    <th scope="row">{id}</th>
                    <td>
                      {workerStatus(worker, visible)}
                      {worker?.incarnation && (
                        <small className="mono">{worker.incarnation}</small>
                      )}
                    </td>
                    <td>{measured(contact, ' s')}</td>
                    <td>{measured(heartbeat, ' s')}</td>
                    <td>{measured(visible ? worker?.capacity : null)}</td>
                    <td>{measured(visible ? worker?.cpu : null, '%')}</td>
                    <td>
                      {measured(
                        visible ? metric(worker?.rss, 1048576) : null,
                        ' MiB',
                      )}
                    </td>
                    <td>
                      <small>
                        CPU{' '}
                        {measured(
                          metric(visible ? worker?.cpuLimit : null, 1000),
                          ' cores',
                        )}
                      </small>
                      <small>
                        Memory{' '}
                        {measured(
                          metric(visible ? worker?.memoryLimit : null, 1048576),
                          ' MiB',
                        )}
                      </small>
                    </td>
                    <td>{measured(visible ? worker?.executions : null)}</td>
                    {snapshot.topology && (
                      <td>
                        {measured(
                          snapshot.topology.participation.find(
                            (item) => item.worker === id,
                          )?.successes,
                        )}
                      </td>
                    )}
                    <td>{measured(rpc, ' ms')}</td>
                    <td>
                      {measured(visible ? worker?.transferBytes : null, ' B')}
                    </td>
                    <td>{measured(goodput, ' KiB/s')}</td>
                  </tr>
                );
              })}
            </tbody>
          </table>
        </EvidenceTable>
      </details>
    </section>
  );
}

function WorkerActivity({
  snapshot,
  lost,
}: {
  readonly snapshot: Snapshot;
  readonly lost: boolean;
}) {
  const entries = snapshot.enrolled.map((identity) => {
    const worker = snapshot.workers.find((item) => item.identity === identity);
    const fresh = currentWorker(snapshot, worker, lost);
    return {
      identity,
      executions: fresh ? (worker?.executions ?? null) : null,
      slots: fresh ? (worker?.capacity ?? null) : null,
      session: workerStatus(worker, fresh),
      committed: snapshot.rows.length
        ? snapshot.rows.filter(
            (row) => row.worker === identity && row.state === 'succeeded',
          ).length
        : null,
    };
  });
  if (!entries.length) return <p>No workers enrolled.</p>;
  const max = Math.max(1, ...entries.map(({ committed }) => committed ?? 0));
  return (
    <figure className="diagnostic-figure">
      <figcaption>Committed task rows by worker</figcaption>
      <p>
        Bars count committed successes in the displayed ledger window. Offered
        slots and sampled executions come from current authenticated sessions.
      </p>
      <ul className="diagnostic-bars">
        {entries.map(({ identity, executions, slots, session, committed }) => (
          <li key={identity}>
            <span>
              <strong>{identity}</strong>
              <small>
                {session} · {measured(slots)} offered slots ·{' '}
                {measured(executions)} execution samples
              </small>
            </span>
            <span className="diagnostic-bar-track" aria-hidden="true">
              {committed !== null && (
                <span style={{ inlineSize: (100 * committed) / max + '%' }} />
              )}
            </span>
            <span>
              {measured(committed)}
              {committed === null ? '' : ' committed'}
            </span>
          </li>
        ))}
      </ul>
    </figure>
  );
}
