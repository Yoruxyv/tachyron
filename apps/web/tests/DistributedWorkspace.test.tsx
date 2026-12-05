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
