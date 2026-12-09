import { ApiError } from './benchmarks';
import { parseCassandraDiagnostics } from './cassandraDiagnostics';
import { parseMatchedPerformance } from './matchedPerformance';
import { parseRecovery } from './recovery';
import { parseStreamDiagnostics } from './streamDiagnostics';
import { parseTopology } from './topology';
import {
  array,
  boolean,
  integer,
  invalid,
  nullable,
  object,
  string,
} from './decode';

const base = '/api/distributed/v1';
const headers = { 'X-Tachyron-Request': '1' };

/** Decode nonnegative interval and clock readings as numbers. */
function scalar(value: unknown) {
  if (typeof value !== 'number' || !Number.isFinite(value) || value < 0)
    throw invalid();
  return value;
}

function row(value: unknown) {
  const raw = object(value);
  const workload = string(raw.workload);
  if (!/^[0-9a-f]{32}$/.test(workload)) throw invalid();
  return {
    workload,
    ordinal: integer(raw.ordinal),
    state: string(raw.state),
    worker: string(raw.worker),
    attempt: integer(raw.attempt),
    digest: nullable(raw.digest, string),
    size: nullable(raw.size_bytes, integer),
  };
}

function worker(value: unknown) {
  const raw = object(value);
  const metrics = nullable(raw.measurements ?? null, counts);
  return {
    identity: string(raw.identity),
    incarnation: nullable(raw.incarnation, string),
    capacity: nullable(raw.capacity, integer),
    age: nullable(raw.last_contact_age_seconds, scalar),
    heartbeatAge: nullable(raw.last_heartbeat_age_seconds ?? null, scalar),
    status: string(raw.status),
    busy: nullable(raw.busy, boolean),
    cpu: nullable(raw.cpu_core_percent, scalar),
    rss: nullable(raw.rss_bytes, integer),
    executions: nullable(raw.execution_samples, integer),
    rpcs: nullable(raw.rpc_samples, integer),
    rpcSeconds: nullable(raw.rpc_elapsed_seconds, scalar),
    transferBytes: nullable(raw.transfer_bytes, integer),
    transferSeconds: nullable(raw.transfer_elapsed_seconds, scalar),
    cpuLimit: metrics?.cpu_limit_milli_cores ?? null,
    memoryLimit: metrics?.memory_limit_bytes ?? null,
  };
}

function sample(value: unknown) {
  const raw = object(value);
  return {
    seconds: scalar(raw.elapsed_seconds),
    successes: nullable(raw.committed_successes, integer),
    accepted: integer(raw.confirmed_logical_ingress_observed),
    terminal: nullable(raw.observed_terminal, integer),
    deliveries: integer(raw.broker_deliveries_observed),
    repeated: integer(raw.repeated_deliveries_observed),
    pending: nullable(raw.broker_pending, integer),
  };
}

const counts = (value: unknown) =>
  Object.fromEntries(
    Object.entries(object(value)).map(([key, count]) => [key, integer(count)]),
  );

function node(value: unknown) {
  const raw = object(value);
  return {
    name: string(raw.node),
    status: string(raw.status),
    age: nullable(raw.age_seconds ?? null, scalar),
    cpu: nullable(raw.cpu_core_percent ?? null, scalar),
    memory: nullable(raw.memory_bytes ?? null, integer),
    memoryLimit: nullable(raw.memory_limit_bytes ?? null, integer),
    cpuLimit: nullable(raw.cpu_limit_cores ?? null, scalar),
  };
}

function topology(value: unknown, observer: string) {
  const snapshot = parseTopology(value, observer);
  const resources = array(object(value).resources, (value) => {
    const raw = object(value);
    const status =
      snapshot.status === 'observed' ? raw.status : 'lifetime unavailable';
    if (status === 'observed') return node(raw);
    if (status === 'stale')
      return node({ ...raw, cpu_core_percent: null, memory_bytes: null });
    return node({ node: raw.node, status });
  });
  return { ...snapshot, resources };
}

function distribution(value: unknown) {
  const raw = object(value);
  return {
    count: integer(raw.samples),
    censored: integer(raw.censored),
    p50: nullable(raw.p50, scalar),
    p95: nullable(raw.p95, scalar),
    p99: nullable(raw.p99, scalar),
  };
}

function backlog(value: unknown) {
  const raw = object(value);
  return {
    status: string(raw.status),
    total: nullable(raw.logical_backlog, integer),
    watermark: nullable(raw.through_sequence ?? null, integer),
    unknown: nullable(raw.unknown ?? null, integer),
    conflicts: nullable(raw.conflicts ?? null, integer),
    firstSequence: nullable(raw.first_sequence ?? null, integer),
    brokerRecords: nullable(raw.broker_records ?? null, integer),
    distinctIds: nullable(raw.distinct_ids ?? null, integer),
    invalidRecords: nullable(raw.invalid_records ?? null, integer),
    duplicateRecords: nullable(raw.duplicate_records ?? null, integer),
    knownPending: nullable(raw.known_pending ?? null, integer),
    wall: nullable(raw.observed_at_unix_seconds ?? null, scalar),
  };
}

/** Validate the bounded distributed summary before rendering it. */
export function parseDistributed(value: unknown) {
  const raw = object(value);
  const mode = string(raw.mode);
  if (raw.version !== 1 || (mode !== 'batch' && mode !== 'stream'))
    throw invalid();
  const workers = array(raw.workers, worker);
  const samples = array(raw.samples, sample);
  const rows = array(raw.rows, row);
  const enrolled = array(raw.enrolled, string);
  const scope = string(raw.clock_scope);
  if (
    workers.length > 8 ||
    enrolled.length > 8 ||
    rows.length > 32 ||
    samples.length > 60
  )
    throw invalid();
  return {
    mode,
    workers,
    samples,
    rows,
    enrolled,
    scope,
    deployment: nullable(raw.deployment_id ?? null, string),
    capturedAt: nullable(raw.observed_at_unix_seconds ?? null, scalar),
    state: string(raw.state),
    ledgerStatus: string(raw.ledger_status),
    coverage: string(raw.ledger_coverage),
    age: nullable(raw.ledger_age_seconds, scalar),
    storageNodes: integer(raw.storage_nodes_configured),
    attempts: nullable(raw.attempts, integer),
    retries: nullable(raw.retries, integer),
    states: nullable(raw.states, counts),
    broker: nullable(raw.broker, (value) =>
      Object.fromEntries(
        Object.entries(object(value)).map(([key, count]) => [
          key,
          nullable(count, integer),
        ]),
      ),
    ),
    brokerStatus: string(raw.broker_status),
    brokerSampledAt: nullable(
      raw.broker_sampled_at_unix_seconds ?? null,
      scalar,
    ),
    streamDeployment: nullable(raw.stream_deployment_id ?? null, string),
    streamCounts: nullable(raw.stream_counts ?? null, counts),
    inputs: array(raw.stream_inputs, string),
    nodes: array(raw.node_resources ?? [], node),
    topology: nullable(raw.topology ?? null, (value) => topology(value, scope)),
    cassandra: nullable(raw.cassandra ?? null, (value) =>
      parseCassandraDiagnostics(value, scope),
    ),
    latencies: Object.entries(object(raw.latencies ?? {})).map(
      ([kind, value]) => ({
        kind,
        ...distribution(value),
      }),
    ),
    backlog: nullable(raw.logical_backlog ?? null, backlog),
  };
}

export type DistributedSummary = ReturnType<typeof parseDistributed>;

async function send(
  path: string,
  token: string,
  signal: AbortSignal,
  init?: RequestInit,
) {
  const requestHeaders = new Headers(init?.headers);
  requestHeaders.set('X-Tachyron-Request', headers['X-Tachyron-Request']);
  if (token) requestHeaders.set('Authorization', `Bearer ${token}`);
  return fetch(base + path, {
    ...init,
    cache: 'no-store',
    signal: AbortSignal.any([signal, AbortSignal.timeout(10000)]),
    headers: requestHeaders,
  });
}

export async function getDistributed(token: string, signal: AbortSignal) {
  const response = await send('/summary', token, signal);
  if (response.status === 404) return null;
  if (response.status === 401) return 'locked' as const;
  if (!response.ok)
    throw new ApiError('Distributed API unavailable', response.status);
  return parseDistributed(await response.json());
}

/** Identify the guide from the local summary challenge without requesting workload data. */
export async function getQuickStartMode(signal: AbortSignal) {
  const response = await send(
    '/summary',
    '',
    AbortSignal.any([signal, AbortSignal.timeout(5000)]),
  );
  const mode = response.headers.get('X-Tachyron-Deployment-Mode');
  if (response.status === 401 && (mode === 'batch' || mode === 'stream'))
    return mode;
  if (response.status !== 404) return 'unavailable';

  const body: unknown = await response.json();
  return object(body).detail === 'distributed_disabled'
    ? 'standalone'
    : 'unavailable';
}

/** Prefer an authenticated observation for a tab that already holds an operator token. */
export async function getQuickStartDeployment(
  token: string,
  signal: AbortSignal,
) {
  const snapshot = token ? await getDistributed(token, signal) : null;
  if (snapshot && snapshot !== 'locked')
    return { mode: snapshot.mode, unlocked: true };
  return { mode: await getQuickStartMode(signal), unlocked: false };
}

export async function getRecovery(token: string, signal: AbortSignal) {
  const response = await send('/recovery', token, signal);
  if (!response.ok)
    throw new ApiError('Recovery observations unavailable', response.status);
  return parseRecovery(await response.json());
}

export async function getMatchedPerformance(
  token: string,
  signal: AbortSignal,
) {
  const response = await send('/performance', token, signal);
  if (!response.ok)
    throw new ApiError('Performance evidence unavailable', response.status);
  return parseMatchedPerformance(await response.json());
}

export async function getStreamDiagnostics(token: string, signal: AbortSignal) {
  const response = await send('/stream', token, signal);
  if (!response.ok)
    throw new ApiError('Stream activity unavailable', response.status);
  return parseStreamDiagnostics(await response.json());
}

export type StreamOffer = {
  event_id: string;
  generation?: number;
  input_id?: string;
  replay?: boolean;
};

export async function controlDistributed(
  action: 'start' | 'stop' | 'publish' | 'backlog-audit',
  token: string,
  signal: AbortSignal,
  offer?: StreamOffer,
) {
  const result = await send('/' + action, token, signal, {
    method: 'POST',
    headers: offer ? { 'Content-Type': 'application/json' } : {},
    body: offer ? JSON.stringify(offer) : null,
  });
  const data = object(await result.json());
  if (action === 'publish' && typeof data.status === 'string') {
    const sequence = nullable(data.sequence, integer);
    if (data.status !== 'accepted' && typeof data.detail === 'string')
      return `${data.status} · ${data.detail}`;
    return sequence === null
      ? string(data.status)
      : `${string(data.status)} · sequence ${sequence}`;
  }
  if (!result.ok)
    throw new ApiError('Request refused or unavailable', result.status);
  return string(data.status);
}

export async function getDistributedFile(
  path: string,
  token: string,
  signal: AbortSignal,
) {
  const result = await send(path, token, signal);
  if (!result.ok)
    throw new ApiError('Distributed evidence unavailable', result.status);
  return result.blob();
}
