import {
  array,
  integer,
  invalid,
  nullable,
  number,
  object,
  string,
} from './decode';

function identity(value: unknown) {
  const text = string(value);
  if (!/^[0-9a-f]{32}$/.test(text)) throw invalid();
  return text;
}

const optionalIdentity = (value: unknown) =>
  nullable(value === '' ? null : value, identity);

function task(raw: Record<string, unknown>) {
  const workload = identity(raw.workload);
  const ordinal = integer(raw.ordinal);
  return { id: `${workload}/${ordinal}`, workload, ordinal };
}

function ownership(raw: Record<string, unknown>) {
  return {
    attempt: integer(raw.attempt),
    worker: string(raw.worker),
    incarnation: optionalIdentity(raw.incarnation),
  };
}

function transition(value: unknown, scope: string) {
  const raw = object(value);
  const revision = integer(raw.revision);
  const lease = integer(raw.lease_until_ms);
  if (
    raw.clock_scope !== scope ||
    integer(raw.previous_revision) + 1 !== revision ||
    lease > 8.64e15
  )
    throw invalid();
  return {
    ...task(raw),
    ...ownership(raw),
    revision,
    seconds: number(raw.elapsed_seconds),
    boot: identity(raw.boot),
    previousBoot: optionalIdentity(raw.previous_owner_boot),
    ownerBoot: optionalIdentity(raw.owner_boot),
    before: string(raw.before_state),
    after: string(raw.after_state),
    reason: string(raw.reason),
    lease,
  };
}

function refusal(value: unknown, scope: string) {
  const raw = object(value);
  if (raw.clock_scope !== scope || raw.status !== 'FAILED_PRECONDITION')
    throw invalid();
  return {
    ...task(raw),
    ...ownership(raw),
    boot: identity(raw.boot),
    seconds: number(raw.elapsed_seconds),
    currentAttempt: integer(raw.current_attempt),
    revision: integer(raw.current_revision),
  };
}

/** Decode the separate, bounded operator recovery read. */
export function parseRecovery(value: unknown) {
  const raw = object(value);
  const scope = identity(raw.clock_scope);
  if (raw.version !== 1) throw invalid();
  const transitions = array(raw.transitions, (value) =>
    transition(value, scope),
  );
  const refusals = array(raw.stale_uploads, (value) => refusal(value, scope));
  const rows = array(raw.rows, (value) => {
    const row = object(value);
    return {
      ...task(row),
      ...ownership(row),
      state: string(row.state),
      revision: integer(row.revision),
      ownerBoot: optionalIdentity(row.owner_boot),
    };
  });
  if (transitions.length > 256 || refusals.length > 48 || rows.length > 32)
    throw invalid();
  return {
    scope,
    profile: string(raw.profile),
    deployment: nullable(raw.deployment_id, identity),
    capturedAt: nullable(raw.observed_at_unix_seconds ?? null, number),
    ledger: string(raw.ledger_status),
    omitted: integer(raw.transitions_omitted),
    refusalsOmitted: integer(raw.stale_uploads_omitted),
    transitions,
    refusals,
    rows,
  };
}

export type RecoveryObservation = ReturnType<typeof parseRecovery>;
