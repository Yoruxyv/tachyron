import { useState } from 'react';
import type { CassandraDiagnostics } from '@/api/cassandraDiagnostics';
import Select from '@/components/Select';

type Ring = NonNullable<CassandraDiagnostics['capture']>;
type Experiment = CassandraDiagnostics['history'][number];

const labels: Record<string, string> = {
  observed: 'Observed ring',
  partial: 'Partial placement coverage',
  stale: 'Stale capture',
  unavailable: 'Operator capture unavailable',
  indeterminate: 'Capture could not be verified for this observer',
};

const phases: Record<string, string> = {
  replica_down: 'Replica stopped',
  majority: 'Majority partition',
  minority: 'Minority partition',
  reply_lost: 'Conditional reply lost',
  healed: 'Serial reconciliation',
};

const membership: Record<string, string> = {
  UN: 'Up · normal',
  DN: 'Down · normal',
  UJ: 'Up · joining',
  DJ: 'Down · joining',
  UL: 'Up · leaving',
  DL: 'Down · leaving',
  UM: 'Up · moving',
  DM: 'Down · moving',
};

function RingTables({ ring }: { readonly ring: Ring }) {
  const aliases = new Map(ring.members.map((node) => [node.id, node.service]));
  return (
    <>
      <p className="mono distributed-evidence-id">{ring.id}</p>
      <p>
        {new Date(ring.at * 1000).toLocaleString()} ·{' '}
        {aliases.get(ring.observer)} observer · RF {ring.replication} in
        observed schema
      </p>
      <section
        className="distributed-table"
        aria-label="Cassandra ring membership"
      >
        <table>
          <thead>
            <tr>
              <th>Node</th>
              <th>Host ID</th>
              <th>DC / rack</th>
              <th>Membership</th>
              <th>Owned tokens</th>
            </tr>
          </thead>
          <tbody>
            {ring.members.map((node) => (
              <tr key={node.id}>
                <th scope="row">{node.service}</th>
                <td className="mono">{node.id}</td>
                <td>
                  {node.dc} / {node.rack}
                </td>
                <td>{membership[node.status] ?? node.status}</td>
                <td>
                  <details>
                    <summary>{node.tokens.length} vnodes</summary>
                    <ul className="mono">
                      {node.tokens.map((token) => (
                        <li key={token}>{token}</li>
                      ))}
                    </ul>
                  </details>
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </section>
      <h3>Natural replica placement</h3>
      <p>
        {ring.placements.length} of {ring.requested} selected partitions matched
        the driver, CQL token and nodetool.
      </p>
      {ring.placements.length > 0 && (
        <section
          className="distributed-table"
          aria-label="Cassandra task partition placement"
        >
          <table>
            <thead>
              <tr>
                <th>Workload</th>
                <th>Shard</th>
                <th>Task ordinal</th>
                <th>Murmur3 token</th>
                <th>Intended replicas</th>
              </tr>
            </thead>
            <tbody>
              {ring.placements.map((partition) => (
                <tr key={`${partition.workload}:${partition.shard}`}>
                  <th scope="row" className="mono">
                    {partition.workload}
                  </th>
                  <td>{partition.shard}</td>
                  <td>{partition.ordinal}</td>
                  <td className="mono">{partition.token}</td>
                  <td>
                    {partition.replicas
                      .map((id) => aliases.get(id) ?? id)
                      .join(', ')}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </section>
      )}
    </>
  );
}

function PartitionPlacement({ ring }: { readonly ring: Ring }) {
  const [selected, setSelected] = useState('');
  const key = (partition: Ring['placements'][number]) =>
    `${partition.workload}/${partition.shard}`;
  const partition =
    ring.placements.find((entry) => key(entry) === selected) ??
    ring.placements[0];
  if (!partition)
    return <p>No verified partition placements in this capture.</p>;
  return (
    <figure className="diagnostic-figure">
      <figcaption>Natural replicas in the captured ring</figcaption>
      <Select
        label="Task partition"
        value={key(partition)}
        onChange={setSelected}
        options={ring.placements.map((entry) => ({
          value: key(entry),
          label: `${entry.workload.slice(0, 8)} · shard ${entry.shard} · task ${entry.ordinal}`,
        }))}
      />
      <ul className="diagnostic-replicas">
        {ring.members.map((node) => {
          const replica = partition.replicas.includes(node.id);
          return (
            <li key={node.id} data-replica={replica}>
              <strong>{node.service}</strong>
              <small>{replica ? 'Natural replica' : 'Ring member'}</small>
            </li>
          );
        })}
      </ul>
      <p>
        {ring.placements.length} of {ring.requested} requested partitions
        verified against this ring.
      </p>
    </figure>
  );
}

function HistoricalTrials({ experiment }: { readonly experiment: Experiment }) {
  return (
    <details>
      <summary>
        {experiment.name} · {experiment.trials.length} observations ·{' '}
        {new Date(experiment.at * 1000).toLocaleDateString()}
      </summary>
      <p className="mono distributed-evidence-id">{experiment.ring}</p>
      <section
        className="distributed-table"
        aria-label="Historical Cassandra trials"
      >
        <table>
          <thead>
            <tr>
              <th>Phase</th>
              <th>Workload / shard</th>
              <th>Reachable / intended</th>
              <th>Response</th>
            </tr>
          </thead>
          <tbody>
            {experiment.trials.map((row) => (
              <tr key={`${row.phase}:${row.workload}:${row.shard}`}>
                <th scope="row">{phases[row.phase] ?? row.phase}</th>
                <td className="mono">
                  {row.workload} / {row.shard}
                </td>
                <td>
                  {row.reachable?.length ?? 'Unavailable'} /{' '}
                  {row.replicas.length}
                </td>
                <td>{row.outcome}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </section>
      <p>Retained artifact references</p>
      <ul className="distributed-evidence-id">
        {experiment.artifacts.map(({ name, digest }) => (
          <li key={name}>
            {name} <code>{digest}</code>
          </li>
        ))}
      </ul>
    </details>
  );
}

export function CassandraPanel({
  diagnostics,
  lost,
}: {
  readonly diagnostics: CassandraDiagnostics;
  readonly lost: boolean;
}) {
  const { configured, capture, history, status } = diagnostics;
  return (
    <section
      className="card distributed-panel"
      aria-label="Cassandra storage diagnostics"
    >
      <h2>Cassandra storage</h2>
      <p>
        Configured RF {configured.rf} in {configured.dc} · {configured.serial}{' '}
        conditional coordination and reconciliation · {configured.commit} commit
      </p>
      <p>
        Natural placement identifies intended task metadata replicas. Mutation
        persistence and availability require separate evidence.
      </p>
      <p>
        {lost && capture
          ? labels.stale
          : (labels[status] ?? labels.unavailable)}
      </p>
      {capture && (
        <>
          <PartitionPlacement key={capture.id} ring={capture} />
          <details>
            <summary>
              Ring identity, token ownership and placement records
            </summary>
            <RingTables ring={capture} />
          </details>
        </>
      )}
      <h3>Historical consistency experiments</h3>
      <p>
        Observe progress or refusal for the identified key and operation under
        each recorded fault.
      </p>
      {history.length === 0 && (
        <p>No historical experiment evidence installed.</p>
      )}
      {history.map((experiment) => (
        <HistoricalTrials
          key={`${experiment.ring}:${experiment.name}`}
          experiment={experiment}
        />
      ))}
    </section>
  );
}
