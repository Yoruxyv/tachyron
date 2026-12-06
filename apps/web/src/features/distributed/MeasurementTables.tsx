import type { DistributedSummary } from '@/api/distributed';

const measure = (value: number | null, unit: string) =>
  value === null
    ? 'Unavailable'
    : `${value.toLocaleString(undefined, { maximumFractionDigits: 2 })}${unit}`;
const labels: Record<string, string> = {
  release_to_first_claim: 'Dispatch release to first claim',
  retry_ready_to_claim: 'Retry ready to claim',
  api_offer_to_puback: 'API offer to PubAck',
  api_offer_to_confirmed_terminal: 'API offer to confirmed outcome',
  api_batch_start_to_finished: 'API batch start to terminal result',
};

/** Render reported container readings with their cgroup scope and freshness. */
export function NodeResources({
  nodes,
  lifetimeBound,
}: {
  readonly nodes: DistributedSummary['nodes'];
  readonly lifetimeBound: boolean;
}) {
  if (!nodes.length) return null;
  return (
    <section className="card distributed-panel">
      <h2>Storage and broker resources</h2>
      <p>
        Container cgroup readings. CPU is percent of one core. Memory includes
        cache.
        {!lifetimeBound && ' Current container lifetime is unverified.'}
      </p>
      <section
        className="distributed-table"
        aria-label="Storage and broker resources"
      >
        <table>
          <thead>
            <tr>
              <th>Node</th>
              <th>Reading</th>
              <th>CPU</th>
              <th>Memory</th>
              <th>CPU limit</th>
              <th>Memory limit</th>
            </tr>
          </thead>
          <tbody>
            {nodes.map((node) => (
              <tr key={node.name}>
                <th scope="row">{node.name}</th>
                <td>
                  {node.status} · {measure(node.age, ' s')}
                </td>
                <td>{measure(node.cpu, '%')}</td>
                <td>
                  {measure(
                    node.memory === null ? null : node.memory / 1048576,
                    ' MiB',
                  )}
                </td>
                <td>{measure(node.cpuLimit, ' cores')}</td>
                <td>
                  {measure(
                    node.memoryLimit === null
                      ? null
                      : node.memoryLimit / 1048576,
                    ' MiB',
                  )}
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </section>
    </section>
  );
}

/** Render nearest-rank measurements and sample coverage for each clock boundary. */
export function LatencyTable({
  latencies,
}: {
  readonly latencies: DistributedSummary['latencies'];
}) {
  if (!latencies.length) return null;
  return (
    <section className="card distributed-panel">
      <h2>Observed latency</h2>
      <p>
        Server clock, in seconds. p95 requires 20 measured samples and p99
        requires 100. Incomplete pairs are censored.
      </p>
      <section
        className="distributed-table"
        aria-label="Observed latency distributions"
      >
        <table>
          <thead>
            <tr>
              <th>Boundary</th>
              <th>Samples</th>
              <th>Censored</th>
              <th>p50</th>
              <th>p95</th>
              <th>p99</th>
            </tr>
          </thead>
          <tbody>
            {latencies.map((row) => (
              <tr key={row.kind}>
                <th scope="row">{labels[row.kind] ?? row.kind}</th>
                <td>{row.count}</td>
                <td>{row.censored}</td>
                <td>{measure(row.p50, ' s')}</td>
                <td>{measure(row.p95, ' s')}</td>
                <td>{measure(row.p99, ' s')}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </section>
    </section>
  );
}
