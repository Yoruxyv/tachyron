import { array, parseDataset } from './decode';
import { parseHealth } from './health';
import { parseRetainedOperations } from './operations';

export const endpoints = [
  {
    path: '/health',
    name: 'Process liveness',
    inspect: (body: unknown) => `Status: ${parseHealth(body).status}`,
  },
  {
    path: '/api/datasets',
    name: 'Dataset registry',
    inspect: (body: unknown) => {
      const datasets = array(body, parseDataset);
      const failures = datasets.filter((dataset) => dataset.error_code).length;
      return `${datasets.length} registered · ${failures} with discovery errors`;
    },
  },
  {
    path: '/api/operations',
    name: 'Operational snapshots',
    inspect: (body: unknown) =>
      `${parseRetainedOperations(body).length} live snapshots retained`,
  },
];

/** Browser-observed result for one GET rather than an aggregated benchmark. */
export interface EndpointResult {
  readonly status: number | null;
  readonly headersMs: number | null;
  readonly detail: string;
  readonly verified: boolean;
}

/** Measure the time until response headers, then verify the endpoint payload. */
export async function diagnoseEndpoint(
  endpoint: (typeof endpoints)[number],
  signal: AbortSignal,
): Promise<EndpointResult> {
  const deadline = AbortSignal.timeout(5000);
  const started = performance.now();
  let response: Response;
  try {
    response = await fetch(endpoint.path, {
      cache: 'no-store',
      headers: { Accept: 'application/json', 'X-Tachyron-Request': '1' },
      signal: AbortSignal.any([signal, deadline]),
    });
  } catch {
    return {
      status: null,
      headersMs: null,
      verified: false,
      detail: deadline.aborted
        ? 'Timed out waiting for headers'
        : 'No HTTP response',
    };
  }

  const observed = {
    status: response.status,
    headersMs: performance.now() - started,
  };
  if (!response.ok)
    return { ...observed, detail: 'Request rejected', verified: false };
  try {
    const body: unknown = await response.json();
    return { ...observed, detail: endpoint.inspect(body), verified: true };
  } catch {
    return {
      ...observed,
      verified: false,
      detail: deadline.aborted
        ? 'Timed out reading response'
        : 'Invalid response body',
    };
  }
}
