import { render, screen, within } from '@testing-library/react';
import { describe, expect, it } from 'vitest';

import { parseCassandraDiagnostics } from '@/api/cassandraDiagnostics';
import { CassandraPanel } from '@/features/distributed/CassandraPanel';

const scope = 'b'.repeat(32);
const deployment = 'a'.repeat(32);
const ring = 'c'.repeat(64);
const host = 'd'.repeat(32);
const workload = 'e'.repeat(32);
const capture = {
  ring_id: ring,
  post_ring_id: ring,
  deployment_id: deployment,
  observer_scope: scope,
  query_host: host,
  captured_at: 100,
  requested_partitions: 2,
  replication: { datacenter1: '3' },
  members: [
    {
      host_id: host,
      service: 'db1',
      dc: 'datacenter1',
      rack: 'rack1',
      status: 'UN',
      tokens: ['9223372036854775807'],
    },
  ],
  placements: [
    {
      workload,
      shard: 0,
      ordinal: 0,
      token: '-9223372036854775808',
      replicas: [host],
    },
  ],
};

const summary = {
  version: 1,
  observer_scope: scope,
  deployment_id: deployment,
  configured: {
    dc: 'datacenter1',
    rf: 3,
    serial: 'LOCAL_SERIAL',
    commit: 'LOCAL_QUORUM',
  },
  history: [],
};

describe('Cassandra storage diagnostics', () => {
  it('keeps placement coverage and signed 64-bit token text exact', () => {
    const diagnostics = parseCassandraDiagnostics(
      { ...summary, status: 'partial', capture },
      scope,
    );
    render(<CassandraPanel diagnostics={diagnostics} lost={false} />);
    expect(screen.getByText('Partial placement coverage')).toBeInTheDocument();
    screen
      .getByText('Ring identity, token ownership and placement records')
      .click();
    expect(
      screen.getByText('1 of 2 selected partitions matched', { exact: false }),
    ).toBeInTheDocument();
    const grid = screen.getByRole('region', {
      name: 'Cassandra task partition placement',
    });
    expect(within(grid).getByText('-9223372036854775808')).toBeInTheDocument();
    expect(within(grid).getByText('db1')).toBeInTheDocument();
  });

  it('labels a retained ring stale when the authenticated connection drops', () => {
    const diagnostics = parseCassandraDiagnostics(
      { ...summary, status: 'observed', capture },
      scope,
    );
    render(<CassandraPanel diagnostics={diagnostics} lost />);
    expect(screen.getByText('Stale capture')).toBeInTheDocument();
    expect(screen.getByText(ring)).toBeInTheDocument();
  });

  it.each(['unavailable', 'indeterminate'])(
    'withholds %s membership',
    (status) => {
      const diagnostics = parseCassandraDiagnostics(
        { ...summary, status, capture },
        scope,
      );
      render(<CassandraPanel diagnostics={diagnostics} lost={false} />);
      expect(
        screen.queryByRole('region', { name: 'Cassandra ring membership' }),
      ).not.toBeInTheDocument();
      expect(
        screen.getByText('LOCAL_QUORUM commit', { exact: false }),
      ).toBeInTheDocument();
    },
  );

  it('rejects a ring from a replaced observer or a changing ring', () => {
    expect(() =>
      parseCassandraDiagnostics(
        {
          ...summary,
          status: 'observed',
          capture: { ...capture, observer_scope: deployment },
        },
        scope,
      ),
    ).toThrow('invalid response');
    expect(() =>
      parseCassandraDiagnostics(
        {
          ...summary,
          status: 'observed',
          capture: { ...capture, post_ring_id: host },
        },
        scope,
      ),
    ).toThrow('invalid response');
  });
});
