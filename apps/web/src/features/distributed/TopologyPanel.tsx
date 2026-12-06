import type { DistributedSummary } from '@/api/distributed';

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
      <p>
        Shared networks show Docker membership. Worker matches use authenticated
        registration samples.
      </p>
      <p className="distributed-topology-scroll">
        Scroll the table for networks, limits and worker matches.
      </p>
      <section
        className="distributed-table"
        aria-label="Configured services and container observations"
      >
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
                        {container.id.slice(0, 12)}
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
      </section>
    </section>
  );
}
