import {
  array,
  boolean,
  integer,
  invalid,
  nullable,
  number,
  object,
  string,
} from './decode';

function phase(value: unknown) {
  const raw = object(value);
  return {
    samples: integer(raw.samples),
    median: nullable(raw.median_ms, number),
  };
}

function comparison(value: unknown) {
  const raw = object(value);
  const delta = raw.median_delta_ms;
  if (typeof delta !== 'number' || !Number.isFinite(delta)) throw invalid();
  return { blocks: integer(raw.blocks), speedup: number(raw.speedup), delta };
}

function fastest(value: unknown) {
  return { ...comparison(value), mode: string(object(value).mode) };
}

function mode(value: unknown) {
  const raw = object(value);
  return {
    name: string(raw.mode),
    boundary: string(raw.boundary),
    slots: integer(raw.slots),
    participants: array(raw.participants, integer),
    participantSamples: integer(raw.participant_samples),
    samples: integer(raw.samples),
    censored: integer(raw.censored),
    warmup: boolean(raw.warmup_verified),
    mean: nullable(raw.mean_ms, number),
    median: nullable(raw.median_ms, number),
    sd: nullable(raw.sd_ms, number),
    rate: nullable(raw.images_per_second, number),
    p50: nullable(raw.p50_ms, number),
    p95: nullable(raw.p95_ms, number),
    p99: nullable(raw.p99_ms, number),
    sequential: nullable(raw.sequential, comparison),
    equalSlots: nullable(raw.equal_slots, comparison),
    fastestLocal: nullable(raw.fastest_local, fastest),
    startup: phase(raw.startup),
    execution: phase(raw.execution),
    download: phase(raw.download),
  };
}

function dataset(value: unknown) {
  const raw = object(value);
  return {
    name: string(raw.name),
    input: string(raw.input_sha256),
    decoded: string(raw.decoded_sha256),
    items: integer(raw.items),
    bytes: integer(raw.input_bytes),
    modes: array(raw.modes, mode),
  };
}

function study(value: unknown) {
  const raw = object(value);
  return {
    revision: string(raw.revision),
    host: string(raw.host),
    conditions: string(raw.conditions),
    pipeline: string(raw.pipeline),
    coldStorageReady: nullable(raw.cold_storage_ready_ns, integer),
    datasets: array(raw.datasets, dataset),
  };
}

export function parseMatchedPerformance(value: unknown) {
  const raw = object(value);
  if (raw.version !== 1) throw invalid();
  return nullable(raw.study, study);
}

export type MatchedPerformance = NonNullable<
  ReturnType<typeof parseMatchedPerformance>
>;
