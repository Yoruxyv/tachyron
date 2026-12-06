import { cleanup, render, screen, within } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';

import DistributedWorkspace from '@/features/distributed/DistributedWorkspace';

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

describe('distributed workspace', () => {
  it('asks for the operator token without rendering control buttons', async () => {
    vi.stubGlobal(
      'fetch',
      vi.fn().mockResolvedValue(new Response(null, { status: 401 })),
    );
    render(<DistributedWorkspace />);
    expect(await screen.findByLabelText('Operator token')).toHaveAttribute(
      'type',
      'password',
    );
    expect(screen.queryByRole('button', { name: 'Start consumer' })).toBeNull();
  });
  it('offers setup when the preview is disabled', async () => {
    vi.stubGlobal(
      'fetch',
      vi.fn().mockResolvedValue(new Response(null, { status: 404 })),
    );
    render(<DistributedWorkspace />);
    expect(
      await screen.findByRole('heading', {
        name: 'Distributed preview is disabled',
      }),
    ).toBeVisible();
    expect(screen.queryByRole('button', { name: 'Start consumer' })).toBeNull();
  });

  it('keeps unavailable task evidence distinct from broker counts', async () => {
    const fixture = {
      version: 1,
      mode: 'stream',
      clock_scope: 'test',
      state: 'running',
      ledger_status: 'indeterminate',
      ledger_coverage: 'partial',
      ledger_age_seconds: null,
      storage_nodes_configured: 3,
      attempts: null,
      retries: null,
      states: null,
      enrolled: ['worker1'],
      workers: [],
      rows: [],
      samples: [],
      broker_status: 'observed',
      broker: {
        retained: 14,
        pending: 2,
        ack_pending: 1,
        exhausted_advisories: 3,
      },
      stream_inputs: ['approved'],
    };
    vi.stubGlobal('fetch', vi.fn().mockResolvedValue(Response.json(fixture)));
    render(<DistributedWorkspace />);
    expect(
      await screen.findByRole('heading', { name: 'Topology and progress' }),
    ).toBeVisible();
    const ledger = screen.getByText('Committed successes').parentElement;
    const broker = screen.getByText('Retained', { exact: true }).parentElement;
    if (!ledger || !broker) throw new Error('Missing measurement row');
    expect(within(ledger).getByText('Unavailable')).toBeVisible();
    expect(within(broker).getByText('14')).toBeVisible();
    expect(
      screen.queryByRole('button', { name: /Verify and download task/ }),
    ).toBeNull();
  });
});

const containerId = 'a1'.repeat(32);
const resource = {
  node: 'db1',
  status: 'observed',
  age_seconds: 3,
  cpu_core_percent: 23,
  memory_bytes: 64 * 1048576,
  cpu_limit_cores: 1,
  memory_limit_bytes: 128 * 1048576,
};

function renderTopology(
  status: string,
  { observer = 'current', reading = resource.status } = {},
) {
  const visible = status === 'observed' || status === 'stale';
  const summary = {
    version: 1,
    mode: 'batch',
    clock_scope: 'current',
    state: 'running',
    ledger_status: 'observed',
    ledger_coverage: 'complete',
    ledger_age_seconds: 3,
    storage_nodes_configured: 1,
    attempts: null,
    retries: null,
    states: null,
    broker: null,
    broker_status: 'unavailable',
    enrolled: [],
    workers: [],
    rows: [],
    samples: [],
    stream_inputs: [],
    node_resources: [resource],
    topology: {
      version: 1,
      status,
      observer_scope: observer,
      project: 'fixture',
      captured_at: visible ? 100 : null,
      services: [
        {
          role: 'db1',
          status,
          container: visible
            ? {
                container_id: containerId,
                started_at: '2026-12-06T00:00:00Z',
                state: 'running',
                health: 'healthy',
                networks: ['storage'],
                cpu_limit_cores: 1,
                memory_limit_bytes: 128 * 1048576,
                change: null,
              }
            : null,
        },
      ],
      participation: [],
      resources: [{ ...resource, status: reading }],
    },
  };
  vi.stubGlobal('fetch', vi.fn().mockResolvedValue(Response.json(summary)));
  render(<DistributedWorkspace />);
}

async function resourceRow() {
  const section = await screen.findByRole('region', {
    name: 'Storage and broker resources',
  });
  return within(section).getByRole('row', { name: /db1/ });
}

describe('distributed topology evidence', () => {
  it('renders observed containers and lifetime-bound readings', async () => {
    renderTopology('observed');
    expect(
      await screen.findByText(/Observed by the operator collector/),
    ).toBeVisible();
    expect(screen.getByTitle(containerId)).toBeVisible();
    const row = await resourceRow();
    expect(within(row).getByText('23%')).toBeVisible();
    expect(within(row).getByText('64 MiB')).toBeVisible();
  });

  it.each([
    ['stale', /Stale snapshot/, true],
    ['unavailable', /Collector snapshot unavailable/, false],
    ['conflicting', /Snapshot rejected/, false],
  ] as const)(
    'withholds live resource readings for a %s snapshot',
    async (status, label, historical) => {
      renderTopology(status);
      const section = await screen.findByRole('region', {
        name: 'Configured services and container observations',
      });
      expect(screen.getAllByText(label)[0]).toBeVisible();
      if (historical) {
        expect(
          within(section).getByText(/Last reported: running/),
        ).toBeVisible();
      } else {
        expect(within(section).queryByTitle(containerId)).toBeNull();
      }
      const row = await resourceRow();
      expect(within(row).getByText(/lifetime unavailable/)).toBeVisible();
      expect(within(row).queryByText('23%')).toBeNull();
      expect(within(row).queryByText('64 MiB')).toBeNull();
    },
  );

  it('rejects observed topology from a different summary observer', async () => {
    renderTopology('observed', { observer: 'prior-boot' });
    expect((await screen.findAllByText(/Snapshot rejected/))[0]).toBeVisible();
    expect(screen.queryByTitle(containerId)).toBeNull();
    expect(
      within(await resourceRow()).getByText(/lifetime unavailable/),
    ).toBeVisible();
  });

  it('withholds readings from a mismatched lifetime without falling back to raw D5 readings', async () => {
    renderTopology('observed', { reading: 'lifetime mismatch' });
    expect(await screen.findByTitle(containerId)).toBeVisible();
    const row = within(await resourceRow());
    expect(row.getByText(/lifetime mismatch/)).toBeVisible();
    expect(row.getAllByText('Unavailable')).toHaveLength(4);
  });
});
