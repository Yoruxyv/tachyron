import {
  array,
  integer,
  invalid,
  nullable,
  number,
  object,
  string,
} from './decode';

function identity(value: unknown, length: number) {
  const id = string(value);
  if (id.length !== length || !/^[0-9a-f]+$/.test(id)) throw invalid();
  return id;
}

function token(value: unknown) {
  const text = string(value);
  if (!/^-?\d{1,19}$/.test(text)) throw invalid();
  return text;
}

function member(value: unknown) {
  const node = object(value);
  return {
    id: identity(node.host_id, 32),
    service: string(node.service),
    dc: string(node.dc),
    rack: string(node.rack),
    status: string(node.status),
    tokens: array(node.tokens, token),
  };
}

function placement(value: unknown) {
  const row = object(value);
  return {
    workload: identity(row.workload, 32),
    shard: integer(row.shard),
    ordinal: integer(row.ordinal),
    token: token(row.token),
    replicas: array(row.replicas, (value) => identity(value, 32)),
  };
}

function capture(value: unknown, scope: string, deployment: string | null) {
  const raw = object(value);
  const id = identity(raw.ring_id, 64);
  if (
    raw.observer_scope !== scope ||
    raw.deployment_id !== deployment ||
    raw.post_ring_id !== id
  )
    throw invalid();
  const members = array(raw.members, member);
  const placements = array(raw.placements, placement);
  const requested = integer(raw.requested_partitions);
  if (members.length > 4 || requested > 8 || placements.length > requested)
    throw invalid();
  return {
    id,
    members,
    placements,
    requested,
    replication: string(object(raw.replication).datacenter1 ?? 'Unavailable'),
    at: number(raw.captured_at),
    observer: identity(raw.query_host, 32),
  };
}

function trial(value: unknown) {
  const row = object(value);
  return {
    phase: string(row.phase),
    outcome: string(row.outcome),
    workload: string(row.workload),
    shard: integer(row.shard),
    replicas: array(row.replicas, (value) => identity(value, 32)),
    reachable: nullable(row.reachable, (ids) =>
      array(ids, (id) => identity(id, 32)),
    ),
  };
}

function experiment(value: unknown) {
  const raw = object(value);
  return {
    name: string(raw.name),
    ring: identity(raw.ring_id, 64),
    at: number(raw.captured_at),
    trials: array(raw.trials, trial),
    artifacts: Object.entries(object(raw.artifacts)).map(([name, digest]) => ({
      name,
      digest: identity(digest, 64),
    })),
  };
}

export function parseCassandraDiagnostics(value: unknown, observer: string) {
  const raw = object(value);
  if (raw.version !== 1 || raw.observer_scope !== observer) throw invalid();
  const deployment = nullable(raw.deployment_id, (value) =>
    identity(value, 32),
  );
  const status = string(raw.status);
  const configuration = object(raw.configured);
  return {
    status,
    capture: ['observed', 'partial', 'stale'].includes(status)
      ? capture(raw.capture, observer, deployment)
      : null,
    configured: {
      dc: string(configuration.dc),
      rf: integer(configuration.rf),
      serial: string(configuration.serial),
      commit: string(configuration.commit),
    },
    history: array(raw.history, experiment),
  };
}

export type CassandraDiagnostics = ReturnType<typeof parseCassandraDiagnostics>;
