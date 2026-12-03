import { useEffect, useRef, useState } from 'react';

import {
  diagnoseEndpoint,
  endpoints,
  type EndpointResult,
} from '@/api/diagnostics';

/** Run one explicit, read-only diagnostic sweep for the current view. */
export default function EndpointDiagnostics() {
  const owner = useRef<AbortController | null>(null);
  const [results, setResults] = useState<EndpointResult[]>([]);
  const [checking, setChecking] = useState(false);
  useEffect(() => () => owner.current?.abort(), []);

  /** Request fixed read-only endpoints and publish only the current result. */
  async function checkEndpoints() {
    if (owner.current) return;
    const request = new AbortController();
    owner.current = request;
    setChecking(true);
    setResults([]);
    try {
      const next = await Promise.all(
        endpoints.map((endpoint) => diagnoseEndpoint(endpoint, request.signal)),
      );
      if (!request.signal.aborted) setResults(next);
    } finally {
      owner.current = null;
      if (!request.signal.aborted) setChecking(false);
    }
  }

  return (
    <section
      className="card stack"
      aria-labelledby="endpoint-diagnostics-heading"
    >
      <div className="api-connection">
        <h2 id="endpoint-diagnostics-heading">Endpoint checks</h2>
        <button
          type="button"
          onClick={() => void checkEndpoints()}
          disabled={checking}
        >
          {checking ? 'Checking endpoints…' : 'Check endpoints'}
        </button>
      </div>
      <p>
        Each check sends one GET. Time to headers includes the browser and local
        proxy. Image-processing times and throughput are measured in Compare.
      </p>
      <output className="sr-only" aria-live="polite">
        {checking
          ? 'Checking endpoints'
          : results.length > 0 && 'Endpoint checks finished'}
      </output>
      <div className="table-scroll">
        <table>
          <caption className="sr-only">Local HTTP endpoint diagnostics</caption>
          <thead>
            <tr>
              <th scope="col">Endpoint</th>
              <th scope="col">HTTP status</th>
              <th scope="col">Time to headers</th>
              <th scope="col">Observation</th>
            </tr>
          </thead>
          <tbody>
            {endpoints.map((endpoint, index) => {
              const result = results[index];
              return (
                <tr key={endpoint.path}>
                  <th scope="row">
                    {endpoint.name} <code>{endpoint.path}</code>
                  </th>
                  <td>{result?.status ?? '—'}</td>
                  <td>
                    {result?.headersMs == null
                      ? '—'
                      : `${result.headersMs.toFixed(1)} ms`}
                  </td>
                  <td>
                    {result?.detail ?? (checking ? 'Checking…' : 'Not checked')}
                  </td>
                </tr>
              );
            })}
          </tbody>
        </table>
      </div>
    </section>
  );
}
