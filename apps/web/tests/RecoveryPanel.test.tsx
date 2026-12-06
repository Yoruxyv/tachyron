import {
  cleanup,
  fireEvent,
  render,
  screen,
  within,
} from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { parseDistributed } from '@/api/distributed';
import { RecoveryPanel } from '@/features/distributed/RecoveryPanel';

const scope = 'a'.repeat(32);
const oldBoot = 'b'.repeat(32);
const boot = 'c'.repeat(32);
const task = { workload: 'd'.repeat(32), ordinal: 0 };
const owner = { worker: 'worker1', incarnation: 'e'.repeat(32), attempt: 1 };

function summary(clockScope = scope) {
  return parseDistributed({
    version: 1,
    mode: 'batch',
    clock_scope: clockScope,
    state: 'running',
    ledger_status: 'observed',
    ledger_coverage: 'bounded_roster',
    ledger_age_seconds: 1,
    storage_nodes_configured: 3,
    attempts: 0,
    retries: 0,
    states: null,
    broker: null,
    broker_status: 'unavailable',
    stream_inputs: [],
    rows: [],
    workers: [],
    samples: [],
    enrolled: [],
  });
}

function response(clockScope = scope) {
  return Response.json({
    version: 1,
    profile: 'batch',
    clock_scope: clockScope,
    deployment_id: 'f'.repeat(32),
    ledger_status: 'indeterminate',
    transitions_omitted: 5,
    stale_uploads_omitted: 0,
    transitions: [
      {
        ...task,
        ...owner,
        clock_scope: clockScope,
        boot,
        previous_owner_boot: oldBoot,
        owner_boot: oldBoot,
        revision: 3,
        previous_revision: 2,
        before_state: 'active',
        after_state: 'queued',
        reason: 'coordinator_recovery',
        elapsed_seconds: 4,
        lease_until_ms: 10000,
      },
    ],
    stale_uploads: [
      {
        ...task,
        ...owner,
        clock_scope: clockScope,
        boot,
        elapsed_seconds: 8,
        current_revision: 4,
        current_attempt: 2,
        status: 'FAILED_PRECONDITION',
      },
    ],
    rows: [],
  });
}

function load() {
  fireEvent.click(
    screen.getByRole('button', { name: 'Load recovery observations' }),
  );
}

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

describe('ownership evidence', () => {
  it('loads on demand, separates refusal from revisions, and labels incomplete coverage', async () => {
    const fetch = vi.fn().mockResolvedValue(response());
    vi.stubGlobal('fetch', fetch);
    render(
      <RecoveryPanel snapshot={summary()} token="operator" lost={false} />,
    );
    expect(fetch).not.toHaveBeenCalled();
    load();
    const timeline = await screen.findByRole('figure', {
      name: 'Latest confirmed changes in this observer',
    });
    expect(
      within(timeline).getByText('Recovered previous owner'),
    ).toBeVisible();
    screen.getByText('Confirmed revisions and owner identities').click();
    expect(screen.getByText(oldBoot)).toBeVisible();
    expect(screen.getByText(/Ledger at capture: indeterminate/)).toBeVisible();
    expect(screen.getByText(/Outside this view: 5 transitions/)).toBeVisible();
    const refusals = screen.getByRole('region', {
      name: 'Rejected stale-owner uploads',
    });
    expect(within(refusals).getByText(/attempt 1 refused/)).toBeVisible();
  });

  it('withholds rows from a previous observer after the summary scope changes', async () => {
    vi.stubGlobal('fetch', vi.fn().mockResolvedValue(response()));
    const { rerender } = render(
      <RecoveryPanel snapshot={summary()} token="operator" lost={false} />,
    );
    load();
    const timeline = await screen.findByRole('figure', {
      name: 'Latest confirmed changes in this observer',
    });
    expect(
      within(timeline).getByText('Recovered previous owner'),
    ).toBeVisible();
    rerender(
      <RecoveryPanel
        snapshot={summary('1'.repeat(32))}
        token="operator"
        lost={false}
      />,
    );
    expect(
      screen.getByText(/Previous observer window is historical/),
    ).toBeVisible();
    expect(screen.queryByText('Recovered previous owner')).toBeNull();
  });

  it('shows unavailable independently of the rest of the dashboard', async () => {
    vi.stubGlobal(
      'fetch',
      vi.fn().mockResolvedValue(new Response(null, { status: 503 })),
    );
    render(
      <RecoveryPanel snapshot={summary()} token="operator" lost={false} />,
    );
    load();
    expect(
      await screen.findByText('Recovery observations unavailable.'),
    ).toBeVisible();
  });
});
