import EndpointDiagnostics from './EndpointDiagnostics';
import type { useApiHealth } from './hooks/useApiHealth';

/** Display liveness separately from read-only endpoint checks. */
export default function ApiStatus({
  health,
}: {
  readonly health: ReturnType<typeof useApiHealth>;
}) {
  const { status, checking, check } = health;
  return (
    <div className="stack">
      <section className="card stack" aria-labelledby="api-connection-heading">
        <div className="api-connection">
          <h2 id="api-connection-heading">API connection</h2>
          <button type="button" onClick={check} disabled={checking}>
            {checking ? 'Checking…' : 'Check connection'}
          </button>
        </div>
        <output aria-live="polite">
          {checking ? 'Checking API connection…' : status}
        </output>
        <p>
          GET <code>/health</code> checks whether the server responds. Workload
          admission is checked on submission.
        </p>
      </section>
      <EndpointDiagnostics />
    </div>
  );
}
