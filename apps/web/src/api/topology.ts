import {
  array,
  integer,
  invalid,
  nullable,
  number,
  object,
  string,
} from './decode';

const statuses = [
  'observed',
  'stale',
  'unavailable',
  'conflicting',
  'missing',
] as const;

function status(value: unknown) {
  const found = statuses.find((candidate) => candidate === value);
  if (found === undefined) throw invalid();
  return found;
}

function container(value: unknown) {
  const raw = object(value);
  const id = string(raw.container_id);
  if (!/^[0-9a-f]{64}$/.test(id)) throw invalid();
  return {
    id,
    startedAt: string(raw.started_at),
    state: string(raw.state),
    health: nullable(raw.health, string),
    networks: array(raw.networks, string),
    cpuLimit: nullable(raw.cpu_limit_cores, number),
    memoryLimit: nullable(raw.memory_limit_bytes, integer),
    change: nullable(raw.change, string),
  };
}

/** Decode the bounded operator observation accompanying a distributed summary. */
export function parseTopology(value: unknown, observer: string) {
  const raw = object(value);
  if (raw.version !== 1) throw invalid();
  const sameObserver = string(raw.observer_scope) === observer;
  const snapshotStatus = sameObserver ? status(raw.status) : 'conflicting';
  const visible = snapshotStatus === 'observed' || snapshotStatus === 'stale';
  const services = array(raw.services, (value) => {
    const service = object(value);
    return {
      role: string(service.role),
      status: visible ? status(service.status) : snapshotStatus,
      container: visible ? nullable(service.container, container) : null,
    };
  });
  const participation = array(raw.participation, (value) => {
    const worker = object(value);
    const match = string(worker.matching_service);
    if (!['matched', 'conflicting', 'unavailable'].includes(match))
      throw invalid();
    return {
      worker: string(worker.worker),
      match: snapshotStatus === 'observed' ? match : 'unavailable',
      successes: integer(worker.successful_rows),
    };
  });
  if (services.length > 16 || participation.length > 8) throw invalid();
  return {
    project: string(raw.project),
    status: snapshotStatus,
    capturedAt: visible ? nullable(raw.captured_at, number) : null,
    services,
    participation: sameObserver ? participation : [],
  };
}
