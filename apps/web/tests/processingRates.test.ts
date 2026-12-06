import { describe, expect, it } from 'vitest';

import type { DistributedSummary } from '@/api/distributed';
import { diagnosticView } from '@/components/distributedNavigation';
import { processingRates } from '@/features/distributed/processingRates';

function sample(
  seconds: number,
  successes: number | null,
  accepted = 0,
): DistributedSummary['samples'][number] {
  return {
    seconds,
    successes,
    terminal: successes,
    accepted,
    pending: null,
    deliveries: 0,
    repeated: 0,
  };
}

describe('processing rates', () => {
  it('includes five-second intervals and observed zero while breaking larger gaps', () => {
    const rates = processingRates([
      sample(0, 2),
      sample(5, 2),
      sample(10.01, 8),
      sample(11.01, 9),
    ]);
    expect(rates.map((row) => row.outputs)).toEqual([0, null, 1]);
    expect(rates.map((row) => row.terminal)).toEqual([0, null, 1]);
  });

  it('withholds missing, repeated and reset counters without suppressing independently valid ingress', () => {
    const rates = processingRates([
      sample(0, 2, 0),
      sample(1, null, 1),
      sample(2, 4, 1),
      sample(2, 4, 1),
      sample(3, 0, 1),
    ]);
    expect(rates.map((row) => row.outputs)).toEqual([null, null, null, null]);
    expect(rates.map((row) => row.ingress)).toEqual([1, 0, null, 0]);
  });
});

it('resolves legacy, prototype and Cassandra route aliases without accepting arbitrary sections', () => {
  expect(diagnosticView('distributed')).toBe('overview');
  expect(diagnosticView('cluster/storage')).toBe('storage');
  expect(diagnosticView('cluster/cassandra')).toBe('storage');
  expect(diagnosticView('cluster/constructor')).toBeNull();
});
