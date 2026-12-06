import {
  cleanup,
  fireEvent,
  render,
  screen,
  within,
} from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { parseDistributed } from '@/api/distributed';
import { StreamPanel } from '@/features/distributed/StreamPanel';

const scope = 'a'.repeat(32);
const deployment = 'b'.repeat(32);

function summary(brokerStatus = 'stale') {
  return parseDistributed({
    version: 1,
    mode: 'stream',
    clock_scope: scope,
    stream_deployment_id: deployment,
    stream_counts: {
      deliveries: 2,
      repeated_logical_ids: 1,
      first_confirmations: 13,
    },
    state: 'running',
    ledger_status: 'indeterminate',
    ledger_coverage: 'partial',
    ledger_age_seconds: null,
    storage_nodes_configured: 3,
    workers: [],
    enrolled: [],
    rows: [],
    samples: [],
    attempts: null,
    retries: null,
    states: null,
    stream_inputs: [],
    broker_status: brokerStatus,
    broker:
      brokerStatus === 'unavailable'
        ? null
        : { retained: 4, pending: 1, ack_floor: 40, redelivered_pending: 2 },
    logical_backlog: {
      status: 'partial',
      logical_backlog: null,
      first_sequence: 34,
      through_sequence: 41,
      observed_at_unix_seconds: 500,
      unknown: 1,
      duplicate_records: 2,
    },
  });
}

function response(clockScope = scope, deploymentId = deployment) {
  const row = { event: 'c'.repeat(32), generation: 2, sequence: 34 };
  return Response.json({
    version: 1,
    clock_scope: clockScope,
    deployment_id: deploymentId,
    observed_at_unix_seconds: 600,
    omitted: 4,
    records: [
      [
        1,
        {
          ...row,
          kind: 'offer',
          status: 'accepted',
          replay: true,
          first_confirmation: false,
        },
      ],
      [
        2,
        {
          ...row,
          kind: 'delivery',
          status: 'ack_indeterminate',
          delivery_count: 2,
          terminal: 'succeeded',
          attempt: 1,
        },
      ],
      [
        3,
        {
          ...row,
          kind: 'offer',
          status: 'capacity_refused',
          replay: false,
          first_confirmation: false,
          sequence: null,
        },
      ],
    ],
  });
}

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

describe('stream diagnostics', () => {
  it('keeps broker ACK progress distinct from partial historical backlog', () => {
    render(<StreamPanel snapshot={summary()} token="operator" lost={false} />);
    expect(screen.getByText('Broker stale.')).toBeVisible();
    expect(screen.getByText('40')).toBeVisible();
    expect(
      screen.getByText(
        /Logical backlog Unavailable · historical audit, partial/,
      ),
    ).toBeVisible();
    expect(screen.getByText(/Sequences 34 through 41/)).toBeVisible();
  });

  it('loads replay, redelivery, verified terminal and refusal evidence on request', async () => {
    const fetch = vi.fn().mockResolvedValue(response());
    vi.stubGlobal('fetch', fetch);
    render(<StreamPanel snapshot={summary()} token="operator" lost={false} />);
    expect(fetch).not.toHaveBeenCalled();
    fireEvent.click(
      screen.getByRole('button', { name: 'Load stream activity' }),
    );
    fireEvent.click(
      await screen.findByText(
        'Stream records, logical IDs and terminal evidence',
      ),
    );
    const rows = within(
      await screen.findByRole('region', {
        name: 'Stream activity observations',
      }),
    );
    expect(rows.getByText('Replay requested')).toBeVisible();
    expect(rows.getByText('Broker redelivery 2')).toBeVisible();
    expect(rows.getByText('ACK unconfirmed')).toBeVisible();
    expect(
      rows.getByText('Verified terminal succeeded · attempt 1'),
    ).toBeVisible();
    expect(rows.getByText('Broker capacity refusal')).toBeVisible();
    expect(
      screen.getByText(/4 earlier records outside this view/),
    ).toBeVisible();
  });

  it.each([
    ['old observer', 'wrong', deployment],
    ['unrelated deployment', scope, 'wrong'],
  ])('withholds %s observations', async (_case, clockScope, deploymentId) => {
    vi.stubGlobal(
      'fetch',
      vi.fn().mockResolvedValue(response(clockScope, deploymentId)),
    );
    render(
      <StreamPanel
        snapshot={summary('unavailable')}
        token="operator"
        lost={false}
      />,
    );
    expect(screen.getByText('Broker unavailable.')).toBeVisible();
    fireEvent.click(
      screen.getByRole('button', { name: 'Load stream activity' }),
    );
    expect(
      await screen.findByText(
        /Activity unavailable for the current deployment/,
      ),
    ).toBeVisible();
    expect(screen.queryByText('ACK unconfirmed')).toBeNull();
  });
});
