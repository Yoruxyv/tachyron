import type { DistributedSummary } from '@/api/distributed';
import { EvidenceTable } from './EvidenceTable';

type Topology = NonNullable<DistributedSummary['topology']>;

const captions: Record<Topology['status'], string> = {
  observed: 'Observed by the operator collector',
  stale: 'Stale snapshot',
  unavailable: 'Collector snapshot unavailable',
  conflicting:
    'Snapshot rejected because it conflicts with this deployment or is invalid',
  missing: 'Container absent',
};

function containerState(service: Topology['services'][number], fresh: boolean) {
  const container = service.container;
  if (!container) return captions[service.status];
  const state = container.state === 'exited' ? 'stopped' : container.state;
  const parts = [
    state,
    container.health,
    fresh ? container.change : null,
  ].filter(Boolean);
  return `${fresh ? '' : 'Last reported: '}${parts.join(' · ')}`;
}

function NetworkMembership({
  topology,
  fresh,
}: {
  readonly topology: Topology;
  readonly fresh: boolean;
}) {
  const networks = new Map<string, string[]>();
  for (const service of topology.services) {
    for (const network of service.container?.networks ?? []) {
      const members = networks.get(network) ?? [];
      members.push(service.role);
      networks.set(network, members);
    }
  }
  return (
    <figure className="diagnostic-figure">
      <figcaption>
        {fresh
          ? 'Observed Docker network membership'
          : 'Last captured Docker network membership'}
      </figcaption>
      {networks.size === 0 ? (
        <p>No network membership observations are available.</p>
      ) : (
        <ul className="diagnostic-membership">
          {[...networks].map(([network, members]) => (
            <li key={network}>
              <strong>{network}</strong>
              <ul>
                {members.map((name) => (
                  <li key={name}>{name}</li>
                ))}
              </ul>
            </li>
          ))}
        </ul>
      )}
      <p>
        Membership describes network attachment. Authenticated sessions are
        reported under Workers &amp; RPC.
      </p>
    </figure>
  );
}

/** Show shared network membership and corroborated worker assignments. */
export function TopologyPanel({
  topology,
  lost,
}: {
  readonly topology: Topology;
  readonly lost: boolean;
}) {
  const capture = topology.capturedAt;
  const fresh = topology.status === 'observed' && !lost;
  const status =
    lost && topology.status === 'observed' ? 'stale' : topology.status;
  return (
    <section className="card distributed-panel">
      <h2>Deployment topology</h2>
      <p>
        {topology.project} · {captions[status]}
        {capture !== null && (
          <> · {new Date(capture * 1000).toLocaleTimeString()}</>
        )}
      </p>
      <NetworkMembership topology={topology} fresh={fresh} />
      <details>
        <summary>Configured services, containers and resource limits</summary>
        <p className="distributed-topology-scroll">
          Scroll the table for networks, limits and worker matches.
        </p>
        <EvidenceTable label="Configured services and container observations">
          <table>
            <thead>
              <tr>
                <th>Configured service</th>
                <th>Container</th>
                <th>Networks</th>
                <th>Docker limits</th>
                <th>Authenticated worker</th>
              </tr>
            </thead>
            <tbody>
              {topology.services.map((service) => {
                const container = service.container;
                const worker = topology.participation.find(
                  (sample) => sample.worker === service.role,
                );
                const memory =
                  container?.memoryLimit == null
                    ? '—'
                    : `${(container.memoryLimit / 1048576).toLocaleString(undefined, { maximumFractionDigits: 1 })} MiB`;
                return (
                  <tr key={service.role}>
                    <th scope="row">{service.role}</th>
                    <td>
                      {containerState(service, fresh)}
                      {container && (
                        <small title={container.id}>
                          <code>{container.id}</code>
                          {!container.startedAt.startsWith('0001-') && (
                            <>
                              {' '}
                              ·{' '}
                              <time dateTime={container.startedAt}>
                                {new Date(container.startedAt).toLocaleString(
                                  undefined,
                                  { timeStyle: 'short', dateStyle: 'short' },
                                )}
                              </time>
                            </>
                          )}
                        </small>
                      )}
                    </td>
                    <td>{container?.networks.join(', ') || '—'}</td>
                    <td>
                      {container
                        ? `${container.cpuLimit ?? '—'} cores · ${memory}`
                        : '—'}
                    </td>
                    <td>{fresh && worker ? worker.match : '—'}</td>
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
