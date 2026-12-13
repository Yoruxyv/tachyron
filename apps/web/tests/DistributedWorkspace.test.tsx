import {
  cleanup,
  fireEvent,
  render,
  screen,
  within,
} from '@testing-library/react';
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
    expect(
      await screen.findByRole('heading', {
        name: 'Distributed access unavailable',
      }),
    ).toBeVisible();
    expect(
      screen.getByText('python -m scripts.compose_launch quick'),
    ).toBeVisible();
    fireEvent.click(screen.getByText('Advanced: enter an operator token'));
    expect(await screen.findByLabelText('Operator token')).toHaveAttribute(
      'type',
      'password',
    );
    expect(screen.queryByRole('button', { name: 'Start consumer' })).toBeNull();
  });
  it('identifies Standalone and explains how to switch modes', async () => {
    vi.stubGlobal(
      'fetch',
      vi.fn().mockResolvedValue(new Response(null, { status: 404 })),
    );
    render(<DistributedWorkspace />);
    expect(
      await screen.findByRole('heading', {
        name: 'This dashboard is connected to Standalone',
      }),
    ).toBeVisible();
    expect(
      screen.getByText('python -m scripts.compose_launch quick'),
    ).toBeVisible();
    expect(screen.getByText(/Stop Standalone to free port 8000/)).toBeVisible();
    expect(screen.queryByRole('button', { name: 'Start consumer' })).toBeNull();
  });

  it.each([true, false])(
    'reports when copying the launch command succeeds or fails (%s)',
    async (success) => {
      vi.stubGlobal(
        'fetch',
        vi.fn().mockResolvedValue(new Response(null, { status: 404 })),
      );
      const original = Object.getOwnPropertyDescriptor(navigator, 'clipboard');
      const writeText = success
        ? vi.fn().mockResolvedValue(undefined)
        : vi.fn().mockRejectedValue(new Error('denied'));
      Object.defineProperty(navigator, 'clipboard', {
        configurable: true,
        value: { writeText },
      });
      try {
        render(<DistributedWorkspace />);
        fireEvent.click(
          await screen.findByRole('button', { name: 'Copy command' }),
        );
        expect(
          await screen.findByText(
            success
              ? 'Command copied.'
              : 'Clipboard unavailable. Select and copy the command above.',
          ),
        ).toBeVisible();
        expect(writeText).toHaveBeenCalledExactlyOnceWith(
          'python -m scripts.compose_launch quick',
        );
      } finally {
        if (original) Object.defineProperty(navigator, 'clipboard', original);
        else Reflect.deleteProperty(navigator, 'clipboard');
      }
    },
  );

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
    const workspace = render(<DistributedWorkspace />);
    expect(
      await screen.findByRole('heading', { name: 'Workload outcomes' }),
    ).toBeVisible();
    const ledger = screen.getByText('Committed successes').parentElement;
    if (!ledger) throw new Error('Missing ledger outcome');
    expect(within(ledger).getByText('Unavailable')).toBeVisible();
    expect(
      screen.queryByRole('button', { name: /Verify and download task/ }),
    ).toBeNull();
    workspace.rerender(<DistributedWorkspace view="stream" />);
    const broker = screen.getByText('Retained', { exact: true }).parentElement;
    if (!broker) throw new Error('Missing transport count');
    expect(within(broker).getByText('14')).toBeVisible();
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

it('keeps one authorized session across diagnostics and locks after a deployment replacement', async () => {
  let deployment = 'a'.repeat(32);
  const authorization: (string | null)[] = [];
  const fixture = {
    version: 1,
    mode: 'batch',
    clock_scope: 'current',
    state: 'running',
    ledger_status: 'observed',
    ledger_coverage: 'bounded_roster',
    ledger_age_seconds: 1,
    storage_nodes_configured: 3,
    attempts: 1,
    retries: 0,
    states: { active: 1 },
    enrolled: [],
    workers: [],
    rows: [],
    samples: [],
    broker_status: 'unavailable',
    broker: null,
    stream_inputs: [],
  };
  vi.stubGlobal(
    'fetch',
    vi.fn((_url: string, init: RequestInit) => {
      const credential = new Headers(init.headers).get('authorization');
      authorization.push(credential);
      return Promise.resolve(
        credential
          ? Response.json({ ...fixture, deployment_id: deployment })
          : new Response(null, { status: 401 }),
      );
    }),
  );
  const app = render(<DistributedWorkspace />);
  fireEvent.click(await screen.findByText('Advanced: enter an operator token'));
  const input = await screen.findByLabelText('Operator token');
  const token = 'fixture-token'.repeat(3);
  fireEvent.change(input, { target: { value: token } });
  fireEvent.click(screen.getByRole('button', { name: 'Unlock workspace' }));
  expect(
    await screen.findByRole('heading', { name: 'Workload outcomes' }),
  ).toBeVisible();
  app.rerender(<DistributedWorkspace view="workers" />);
  expect(screen.getByRole('heading', { name: 'Worker health' })).toBeVisible();
  app.rerender(<DistributedWorkspace view="stream" />);
  expect(
    screen.getByRole('heading', {
      name: 'Stream is unavailable in the batch profile',
    }),
  ).toBeVisible();
  expect(authorization).toEqual([null, `Bearer ${token}`]);
  deployment = 'b'.repeat(32);
  expect(
    await screen.findByText(
      'Deployment changed. Unlock the current workspace to continue.',
      {},
      { timeout: 5000 },
    ),
  ).toBeVisible();
  expect(authorization).toEqual([
    null,
    `Bearer ${token}`,
    `Bearer ${token}`,
    null,
  ]);
  expect(screen.queryByRole('heading', { name: 'Worker health' })).toBeNull();
});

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
  render(<DistributedWorkspace view="infrastructure" />);
}

async function openContainerEvidence() {
  fireEvent.click(
    await screen.findByText(
      'Configured services, containers and resource limits',
    ),
  );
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
    await openContainerEvidence();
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
      await openContainerEvidence();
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
    await openContainerEvidence();
    expect(await screen.findByTitle(containerId)).toBeVisible();
    const row = within(await resourceRow());
    expect(row.getByText(/lifetime mismatch/)).toBeVisible();
    expect(row.getAllByText('Unavailable')).toHaveLength(4);
  });
});
