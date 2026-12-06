import { useCallback, useEffect, useRef, useState } from 'react';

import {
  diagnoseEndpoint,
  endpoints,
  type EndpointResult,
} from '@/api/diagnostics';

/** Run one read-only sweep upon entry and share its liveness result with the sidebar. */
export default function EndpointDiagnostics({
  reportConnection,
}: {
  readonly reportConnection: (online: boolean) => void;
}) {
  const owner = useRef<AbortController | null>(null);
  const [results, setResults] = useState<EndpointResult[]>([]);
  const [checking, setChecking] = useState(false);
  const checkEndpoints = useCallback(async () => {
    if (owner.current) return;
    const request = new AbortController();
    owner.current = request;
    setChecking(true);
    setResults([]);
    try {
      const next = await Promise.all(
        endpoints.map(async (endpoint) => {
          const result = await diagnoseEndpoint(endpoint, request.signal);
          if (endpoint.path === '/health' && !request.signal.aborted)
            reportConnection(result.verified);
          return result;
        }),
      );
      if (!request.signal.aborted) setResults(next);
    } finally {
      if (owner.current === request) owner.current = null;
      if (!request.signal.aborted) setChecking(false);
    }
  }, [reportConnection]);

  useEffect(() => {
    // Defer the first sweep so Strict Mode's setup rehearsal starts no requests.
    const timer = window.setTimeout(() => void checkEndpoints(), 0);
    return () => {
      window.clearTimeout(timer);
      owner.current?.abort();
      owner.current = null;
    };
  }, [checkEndpoints]);

  return (
    <section
      className="card stack endpoint-diagnostics"
      data-tour-target="api"
      aria-labelledby="endpoint-diagnostics-heading"
    >
      <div className="api-connection">
        <h2 id="endpoint-diagnostics-heading">Connection and endpoints</h2>
        <button
          type="button"
          onClick={() => void checkEndpoints()}
          aria-disabled={checking}
        >
          Refresh diagnostics
        </button>
      </div>
      <p>
        Process liveness and read-only API checks. Time to headers includes the
        browser and local proxy.
      </p>
      <output className="sr-only" aria-live="polite">
        {checking
          ? 'Checking endpoints'
          : results.length > 0 && 'Diagnostics finished'}
      </output>
      <table>
        <caption className="sr-only">Local HTTP endpoint diagnostics</caption>
        <thead>
          <tr>
            <th scope="col">Endpoint</th>
            <th scope="col">HTTP status</th>
            <th scope="col">Time to headers</th>
            <th scope="col">Result</th>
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
                <td>{result?.status ?? 'Unavailable'}</td>
                <td>
                  {result?.headersMs == null
                    ? 'Unavailable'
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
    </section>
  );
}
