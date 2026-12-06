import { useEffect, useRef, useState, type SubmitEvent } from 'react';
import {
  CategoryScale,
  Chart,
  Legend,
  LinearScale,
  LineController,
  LineElement,
  PointElement,
  Tooltip,
} from 'chart.js';

import {
  controlDistributed,
  getDistributed,
  getDistributedFile,
  type DistributedSummary,
  type StreamOffer,
} from '@/api/distributed';
import ChartBoundary from '@/components/ChartBoundary';
import { NodeResources, LatencyTable } from './MeasurementTables';
import { TopologyPanel } from './TopologyPanel';
import { RecoveryPanel } from './RecoveryPanel';
import './distributed.css';

type Snapshot = DistributedSummary;
const unavailable = 'Unavailable';
const measured = (value: number | null | undefined, unit = '') =>
  value === null || value === undefined
    ? unavailable
    : `${value.toLocaleString(undefined, { maximumFractionDigits: 2 })}${unit}`;
const metric = (value: number | null, divisor: number) =>
  value === null ? null : value / divisor;

function useRequestOwner() {
  const request = useRef<AbortController | null>(null);
  useEffect(() => {
    const controller = new AbortController();
    request.current = controller;
    return () => controller.abort();
  }, []);
  return request;
}

function useCluster(token: string) {
  const [snapshot, setSnapshot] = useState<Snapshot | null | 'locked'>();
  const [lost, setLost] = useState(false);
  useEffect(() => {
    const controller = new AbortController();
    let next: number | undefined;
    const poll = async () => {
      let keepPolling = true;
      try {
        const sample = await getDistributed(token, controller.signal);
        keepPolling = sample !== 'locked';
        if (!controller.signal.aborted) {
          setSnapshot(sample);
          setLost(false);
        }
      } catch {
        if (!controller.signal.aborted) setLost(true);
      } finally {
        if (!controller.signal.aborted && keepPolling)
          next = window.setTimeout(() => void poll(), 2000);
      }
    };
    void poll();
    return () => {
      controller.abort();
      window.clearTimeout(next);
    };
  }, [token]);
  return { snapshot, lost };
}

function contactAge(
  value: number | null | undefined,
  sampleAge: number | null,
) {
  return value == null || sampleAge === null ? null : value + sampleAge;
}

function normalizedRate(
  total: number | null,
  denominator: number | null,
  scale: number,
) {
  return total === null || !denominator ? null : (total * scale) / denominator;
}

function WorkerTable({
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
      <section className="distributed-table" aria-label="Worker readings">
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
              const visible =
                !lost &&
                contact !== null &&
                contact < 12 &&
                worker?.status === 'observed' &&
                snapshot.ledgerStatus === 'observed' &&
                snapshot.state === 'running';
              const rpc = visible
                ? normalizedRate(worker.rpcSeconds, worker.rpcs, 1000)
                : null;
              const goodput = visible
                ? normalizedRate(
                    worker.transferBytes,
                    worker.transferSeconds,
                    1 / 1024,
                  )
                : null;
              let status = unavailable;
              if (visible) status = worker.busy ? 'Busy' : 'Registered';
              else if (worker?.incarnation) status = 'Stale';
              const heartbeat = contactAge(worker?.heartbeatAge, snapshot.age);
              return (
                <tr key={id}>
                  <th scope="row">{id}</th>
                  <td>
                    {status}
                    {worker?.incarnation && (
                      <small>{worker.incarnation.slice(0, 8)}</small>
                    )}
                  </td>
                  <td>{measured(contact, ' s')}</td>
                  <td>{measured(heartbeat, ' s')}</td>
                  <td>{measured(visible ? worker?.capacity : null)}</td>
                  <td>{measured(visible ? worker.cpu : null, '%')}</td>
                  <td>
                    {measured(
                      visible ? metric(worker.rss, 1048576) : null,
                      ' MiB',
                    )}
                  </td>
                  <td>
                    <small>
                      CPU{' '}
                      {measured(
                        metric(visible ? worker.cpuLimit : null, 1000),
                        ' cores',
                      )}
                    </small>
                    <small>
                      Memory{' '}
                      {measured(
                        metric(visible ? worker.memoryLimit : null, 1048576),
                        ' MiB',
                      )}
                    </small>
                  </td>
                  <td>{measured(visible ? worker.executions : null)}</td>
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
                    {measured(visible ? worker.transferBytes : null, ' B')}
                  </td>
                  <td>{measured(goodput, ' KiB/s')}</td>
                </tr>
              );
            })}
          </tbody>
        </table>
      </section>
    </section>
  );
}

Chart.register(
  CategoryScale,
  LinearScale,
  LineController,
  LineElement,
  PointElement,
  Legend,
  Tooltip,
);

function RateChart({
  rows,
  stream,
}: {
  readonly rows: readonly {
    time: number;
    outputs: number | null;
    ingress: number | null;
  }[];
  readonly stream: boolean;
}) {
  const canvas = useRef<HTMLCanvasElement>(null);
  useEffect(() => {
    if (!canvas.current) return;
    const color = getComputedStyle(canvas.current).color;
    const datasets = [
      {
        label: 'Committed outputs/s',
        data: rows.map((row) => row.outputs),
        borderColor: '#6abce6',
      },
    ];
    if (stream)
      datasets.push({
        label: 'API-confirmed events/s',
        data: rows.map((row) => row.ingress),
        borderColor: '#dc9d70',
      });
    const chart = new Chart(canvas.current, {
      type: 'line',
      data: { labels: rows.map((row) => `${row.time} s`), datasets },
      options: {
        color,
        animation: false,
        maintainAspectRatio: false,
        scales: {
          x: { ticks: { color } },
          y: { beginAtZero: true, ticks: { color } },
        },
        elements: { point: { radius: 1 } },
      },
    });
    return () => chart.destroy();
  }, [rows, stream]);
  return (
    <div className="distributed-chart" aria-hidden="true">
      <canvas ref={canvas} />
    </div>
  );
}

function Performance({ snapshot }: { readonly snapshot: Snapshot }) {
  const values = snapshot.samples.slice(1).map((sample, index) => {
    const prior = snapshot.samples[index] ?? sample;
    const elapsed = sample.seconds - prior.seconds;
    const rate = (after: number | null, before: number | null) =>
      after !== null &&
      before !== null &&
      elapsed > 0 &&
      elapsed <= 5 &&
      after >= before
        ? (after - before) / elapsed
        : null;
    return {
      time: Math.round(sample.seconds),
      outputs: rate(sample.successes, prior.successes),
      terminal: rate(sample.terminal, prior.terminal),
      ingress: rate(sample.accepted, prior.accepted),
      pending: sample.pending,
    };
  });
  return (
    <section className="card distributed-panel">
      <h2>Observed processing rates</h2>
      <p>
        Per-second changes in this observation window. Gaps break the series.
      </p>
      {values.some((item) => item.outputs !== null) ? (
        <ChartBoundary>
          <RateChart rows={values} stream={snapshot.mode === 'stream'} />
        </ChartBoundary>
      ) : (
        <p>No comparable samples yet.</p>
      )}
      <details>
        <summary>Rate samples</summary>
        <section className="distributed-table" aria-label="Rate samples table">
          <table>
            <thead>
              <tr>
                <th>Observer seconds</th>
                <th>Outputs/s</th>
                <th>Terminal tasks/s</th>
                {snapshot.mode === 'stream' && (
                  <>
                    <th>API ingress/s</th>
                    <th>Broker pending</th>
                  </>
                )}
              </tr>
            </thead>
            <tbody>
              {values.map((item, index) => (
                <tr key={`${item.time}-${index}`}>
                  <td>{item.time}</td>
                  <td>{measured(item.outputs)}</td>
                  <td>{measured(item.terminal)}</td>
                  {snapshot.mode === 'stream' && (
                    <>
                      <td>{measured(item.ingress)}</td>
                      <td>{measured(item.pending)}</td>
                    </>
                  )}
                </tr>
              ))}
            </tbody>
          </table>
        </section>
      </details>
    </section>
  );
}

function StreamControls({
  inputs,
  busy,
  offer,
}: {
  readonly inputs: readonly string[];
  readonly busy: boolean;
  readonly offer: (data: StreamOffer) => void;
}) {
  const [input, setInput] = useState('');
  const [id, setId] = useState('');
  function submit(event: SubmitEvent<HTMLFormElement>) {
    event.preventDefault();
    const identity = id || crypto.randomUUID();
    setId(identity);
    offer(
      input ? { event_id: identity, input_id: input } : { event_id: identity },
    );
  }
  return (
    <form className="distributed-controls" onSubmit={submit}>
      <label>
        <span>Approved stream input</span>
        <select
          value={input}
          onChange={(event) => setInput(event.target.value)}
          disabled={busy}
        >
          <option value="">Use staged bytes</option>
          {inputs.map((name) => (
            <option key={name}>{name}</option>
          ))}
        </select>
      </label>
      <label>
        <span>Event UUID</span>
        <input
          value={id}
          onChange={(event) => setId(event.target.value)}
          placeholder="Generated for a new input"
          minLength={32}
          maxLength={36}
          disabled={busy}
        />
      </label>
      <button
        type="submit"
        className="primary"
        disabled={busy || (!input && !id)}
      >
        Offer event
      </button>
      <button
        type="button"
        disabled={!id || busy}
        onClick={() => offer({ event_id: id, replay: true })}
      >
        Replay staged event
      </button>
    </form>
  );
}

function ClusterControls({
  snapshot,
  canControl,
  token,
}: {
  readonly snapshot: Snapshot;
  readonly canControl: boolean;
  readonly token: string;
}) {
  const [busy, setBusy] = useState(false);
  const [message, setMessage] = useState('');
  const owner = useRequestOwner();
  const running = snapshot.state === 'running' || snapshot.state === 'starting';
  const paused = snapshot.state === 'stopping';
  async function act(
    action: 'start' | 'stop' | 'publish' | 'backlog-audit',
    data?: StreamOffer,
  ) {
    const controller = owner.current;
    if (!controller) return;
    setBusy(true);
    try {
      setMessage(
        await controlDistributed(action, token, controller.signal, data),
      );
    } catch {
      if (!controller.signal.aborted)
        setMessage(
          'Request could not be confirmed. Check workload status before retrying.',
        );
    } finally {
      if (!controller.signal.aborted) setBusy(false);
    }
  }
  return (
    <section className="card distributed-panel">
      <h2>Workload controls</h2>
      <p>Resize to 256 × 256 grayscale · {snapshot.state}</p>
      <div className="distributed-controls">
        <button
          type="button"
          className="primary"
          disabled={
            !canControl ||
            busy ||
            running ||
            paused ||
            snapshot.backlog?.status === 'running'
          }
          onClick={() => void act('start')}
        >
          {snapshot.mode === 'stream'
            ? 'Start consumer'
            : 'Start or resume batch'}
        </button>
        <button
          type="button"
          disabled={!canControl || busy || !running}
          onClick={() => void act('stop')}
        >
          {snapshot.mode === 'stream' ? 'Pause consumer' : 'Cancel batch'}
        </button>
        {snapshot.mode === 'stream' && (
          <button
            type="button"
            disabled={
              !canControl ||
              busy ||
              running ||
              paused ||
              snapshot.backlog?.status === 'running'
            }
            onClick={() => void act('backlog-audit')}
          >
            Audit retained backlog
          </button>
        )}
      </div>
      {snapshot.mode === 'stream' && (
        <StreamControls
          inputs={snapshot.inputs}
          busy={busy || !canControl}
          offer={(data) => void act('publish', data)}
        />
      )}
      {message && <output aria-live="polite">{message}</output>}
    </section>
  );
}

function Results({
  snapshot,
  token,
}: {
  readonly snapshot: Snapshot;
  readonly token: string;
}) {
  const [notice, setNotice] = useState('');
  const owner = useRequestOwner();
  async function download(path: string, name: string) {
    const controller = owner.current;
    if (!controller) return;
    try {
      const data = await getDistributedFile(path, token, controller.signal);
      const url = URL.createObjectURL(data);
      const link = document.createElement('a');
      link.href = url;
      link.download = name;
      link.click();
      window.setTimeout(() => URL.revokeObjectURL(url), 1000);
      setNotice('Download verified by the API.');
    } catch {
      if (!controller.signal.aborted)
        setNotice('The requested evidence could not be verified or read.');
    }
  }
  return (
    <section className="card distributed-panel">
      <div className="panel-heading">
        <h2>Observed task outcomes</h2>
        <button
          type="button"
          onClick={() =>
            void download('/evidence', 'tachyron-distributed-v1.json')
          }
        >
          Export evidence
        </button>
      </div>
      {snapshot.rows.length ? (
        <section
          className="distributed-table"
          aria-label="Observed task outcomes"
        >
          <table>
            <thead>
              <tr>
                <th>Task</th>
                <th>Outcome</th>
                <th>Attempt</th>
                <th>Worker</th>
                <th>Committed reference</th>
                <th>Result</th>
              </tr>
            </thead>
            <tbody>
              {snapshot.rows.map((row) => (
                <tr key={`${row.workload}/${row.ordinal}`}>
                  <th scope="row" title={row.workload}>
                    {row.workload.slice(0, 8)} / {row.ordinal}
                  </th>
                  <td>{row.state}</td>
                  <td>{row.attempt}</td>
                  <td>{row.worker || unavailable}</td>
                  <td>
                    {row.digest ? (
                      <code title={row.digest}>
                        {row.digest.slice(0, 12)} · {measured(row.size, ' B')}
                      </code>
                    ) : (
                      unavailable
                    )}
                  </td>
                  <td>
                    {row.state === 'succeeded' && (
                      <button
                        type="button"
                        aria-label={`Verify and download task ${row.ordinal} from ${row.workload}`}
                        onClick={() =>
                          void download(
                            `/results/${row.workload}/${row.ordinal}`,
                            `${row.workload}-${row.ordinal}.png`,
                          )
                        }
                      >
                        Verify &amp; download
                      </button>
                    )}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </section>
      ) : (
        <p>No task rows have been observed.</p>
      )}
      {notice && <output aria-live="polite">{notice}</output>}
    </section>
  );
}

/** Separate operator workspace for the opt-in distributed preview. */
export default function DistributedWorkspace() {
  const [credential, setCredential] = useState({ token: '', revision: 0 });
  const setToken = (token: string) =>
    setCredential((prior) => ({ token, revision: prior.revision + 1 }));
  return (
    <OperatorWorkspace
      key={credential.revision}
      token={credential.token}
      setToken={setToken}
    />
  );
}

function OperatorWorkspace({
  token,
  setToken,
}: {
  readonly token: string;
  readonly setToken: (token: string) => void;
}) {
  const { snapshot, lost } = useCluster(token);
  if (snapshot === 'locked')
    return <OperatorAccess enter={setToken} rejected={Boolean(token)} />;
  const title =
    snapshot === null
      ? 'Distributed preview is disabled'
      : 'Connecting to distributed API';
  if (!snapshot)
    return (
      <section className="card distributed-panel">
        <h2>{lost ? 'Distributed API unavailable' : title}</h2>
        <p>
          {snapshot === null
            ? 'Enable the distributed observability profile on the local server to open this workspace.'
            : 'The dashboard checks the operator API for an observation.'}
        </p>
      </section>
    );
  const broker = snapshot.broker;
  return (
    <div className="stack distributed-workspace">
      {lost && (
        <output className="notice">
          Connection unavailable. The values below are from the last received
          observation.
        </output>
      )}
      <div className="distributed-controls">
        <button type="button" onClick={() => setToken('')}>
          Lock distributed workspace
        </button>
      </div>
      <ClusterControls snapshot={snapshot} canControl={!lost} token={token} />
      <section className="card distributed-panel">
        <h2>Topology and progress</h2>
        <p>
          {snapshot.mode === 'batch' ? 'Finite batch' : 'Continuous stream'} ·{' '}
          {snapshot.storageNodes} configured Cassandra nodes ·{' '}
          {snapshot.enrolled.length} enrolled workers
          {snapshot.mode === 'stream' ? ' · one JetStream broker' : ''}
        </p>
        <p>
          Ledger {snapshot.ledgerStatus} ·{' '}
          {snapshot.coverage === 'partial'
            ? 'partial observation window'
            : 'configured batch roster'}{' '}
          · age {measured(snapshot.age, ' s')}
        </p>
        <dl className="distributed-stats">
          <div>
            <dt>Queued</dt>
            <dd>
              {measured(snapshot.states ? (snapshot.states.queued ?? 0) : null)}
            </dd>
          </div>
          <div>
            <dt>Active</dt>
            <dd>
              {measured(snapshot.states ? (snapshot.states.active ?? 0) : null)}
            </dd>
          </div>
          <div>
            <dt>Committed successes</dt>
            <dd>
              {measured(
                snapshot.states ? (snapshot.states.succeeded ?? 0) : null,
              )}
            </dd>
          </div>
          <div>
            <dt>Failed, exhausted or cancelled</dt>
            <dd>
              {measured(
                snapshot.states
                  ? (snapshot.states.image_failed ?? 0) +
                      (snapshot.states.exhausted ?? 0) +
                      (snapshot.states.cancelled ?? 0)
                  : null,
              )}
            </dd>
          </div>
          <div>
            <dt>Attempts</dt>
            <dd>{measured(snapshot.attempts)}</dd>
          </div>
          <div>
            <dt>Retries</dt>
            <dd>{measured(snapshot.retries)}</dd>
          </div>
        </dl>
      </section>
      <Infrastructure snapshot={snapshot} lost={lost} />
      <WorkerTable snapshot={snapshot} lost={lost} />
      {snapshot.mode === 'stream' && (
        <section className="card distributed-panel">
          <h2>Stream transport</h2>
          <p>
            Broker {snapshot.brokerStatus}. Pending and exhausted records are
            transport observations.
          </p>
          <p>
            Logical backlog {measured(snapshot.backlog?.total)} · audit{' '}
            {snapshot.backlog?.status ?? 'unavailable'}
            {snapshot.backlog?.watermark != null && (
              <> · through broker sequence {snapshot.backlog.watermark}</>
            )}
            {snapshot.backlog?.wall != null && (
              <>
                {' '}
                · {new Date(snapshot.backlog.wall * 1000).toLocaleTimeString()}
              </>
            )}
          </p>
          <dl className="distributed-stats">
            <div>
              <dt>Retained</dt>
              <dd>{measured(broker?.retained)}</dd>
            </div>
            <div>
              <dt>Pending</dt>
              <dd>{measured(broker?.pending)}</dd>
            </div>
            <div>
              <dt>Awaiting ACK</dt>
              <dd>{measured(broker?.ack_pending)}</dd>
            </div>
            <div>
              <dt>Exhaustion advisories</dt>
              <dd>{measured(broker?.exhausted_advisories)}</dd>
            </div>
            <div>
              <dt>Repeated deliveries observed</dt>
              <dd>{measured(snapshot.samples.at(-1)?.repeated)}</dd>
            </div>
          </dl>
        </section>
      )}
      <Performance snapshot={snapshot} />
      <LatencyTable latencies={snapshot.latencies} />
      <RecoveryPanel snapshot={snapshot} token={token} lost={lost} />
      <Results snapshot={snapshot} token={token} />
    </div>
  );
}

function Infrastructure({
  snapshot,
  lost,
}: {
  readonly snapshot: Snapshot;
  readonly lost: boolean;
}) {
  const topology = snapshot.topology;
  if (!topology)
    return <NodeResources nodes={snapshot.nodes} lifetimeBound={false} />;
  return (
    <>
      <TopologyPanel topology={topology} lost={lost} />
      {!lost && <NodeResources nodes={topology.resources} lifetimeBound />}
    </>
  );
}

function OperatorAccess({
  enter,
  rejected,
}: {
  readonly enter: (token: string) => void;
  readonly rejected: boolean;
}) {
  const [value, setValue] = useState('');
  return (
    <section className="card distributed-panel">
      <h2>Distributed operator access</h2>
      {rejected && <output>The server refused the operator token.</output>}
      <form
        className="distributed-controls"
        onSubmit={(event) => {
          event.preventDefault();
          enter(value);
        }}
      >
        <label>
          <span>Operator token</span>
          <input
            type="password"
            autoComplete="off"
            minLength={32}
            maxLength={128}
            required
            value={value}
            onChange={(event) => setValue(event.target.value)}
          />
        </label>
        <button type="submit" className="primary">
          Unlock workspace
        </button>
      </form>
    </section>
  );
}
