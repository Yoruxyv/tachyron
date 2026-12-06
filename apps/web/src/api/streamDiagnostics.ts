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

function activity(value: unknown) {
  if (!Array.isArray(value) || value.length !== 2) throw invalid();
  const seconds = number(value[0]);
  const row = object(value[1]);
  const shared = {
    seconds,
    event: nullable(row.event, string),
    generation: nullable(row.generation, integer),
    status: string(row.status),
    sequence: nullable(row.sequence, integer),
  };
  if (row.kind === 'offer')
    return {
      ...shared,
      kind: 'offer' as const,
      replay: boolean(row.replay),
      first: boolean(row.first_confirmation),
    };
  if (row.kind !== 'delivery') throw invalid();
  return {
    ...shared,
    kind: 'delivery' as const,
    deliveries: integer(row.delivery_count),
    terminal: nullable(row.terminal, string),
    attempt: nullable(row.attempt, integer),
  };
}

/** Decode process-scoped observations for the authenticated stream view. */
export function parseStreamDiagnostics(value: unknown) {
  const raw = object(value);
  if (raw.version !== 1) throw invalid();
  const records = array(raw.records, activity);
  if (records.length > 40) throw invalid();
  return {
    scope: string(raw.clock_scope),
    deployment: nullable(raw.deployment_id, string),
    capturedAt: number(raw.observed_at_unix_seconds),
    omitted: integer(raw.omitted),
    records,
  };
}

export type StreamDiagnostics = ReturnType<typeof parseStreamDiagnostics>;
