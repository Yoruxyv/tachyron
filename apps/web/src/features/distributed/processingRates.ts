import type { DistributedSummary } from '@/api/distributed';

/** Derive rates only between consecutive samples in one bounded observer window. */
export function processingRates(samples: DistributedSummary['samples']) {
  return samples.slice(1).map((sample, index) => {
    const prior = samples[index] ?? sample;
    const elapsed = sample.seconds - prior.seconds;
    const rate = (after: number | null, before: number | null) =>
      after !== null &&
      before !== null &&
      elapsed > 0 &&
      elapsed <= 5 &&
      after >= before
        ? (after - before) / elapsed
        : null;
    return {
      time: Math.round(sample.seconds),
      outputs: rate(sample.successes, prior.successes),
      terminal: rate(sample.terminal, prior.terminal),
      ingress: rate(sample.accepted, prior.accepted),
      pending: sample.pending,
    };
  });
}
