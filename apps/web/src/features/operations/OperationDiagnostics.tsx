import { useEffect, useRef, useState } from 'react';

import { ApiError } from '@/api/benchmarks';
import { getOperationDiagnostics } from '@/api/operations';

/**
 * Offer an explicit download of the server's shareable diagnostic summary.
 *
 * @param props - Inputs for this view or operation.
 * @param props.runId - Operational run identifier for admission recovery or monitoring.
 * @returns The rendered view for the current inputs.
 */
export default function OperationDiagnostics({
  runId,
}: {
  readonly runId: string;
}) {
  const owner = useRef<AbortController | null>(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState('');
  useEffect(() => () => owner.current?.abort(), []);

  /** Request the shareable summary and release temporary browser download resources. */
  async function download() {
    if (owner.current) return;
    const request = new AbortController();
    owner.current = request;
    setLoading(true);
    setError('');
    try {
      const summary = await getOperationDiagnostics(runId, request.signal);
      if (request.signal.aborted) return;
      const url = URL.createObjectURL(
        new Blob([JSON.stringify(summary, null, 2), '\n'], {
          type: 'application/json',
        }),
      );
      const link = document.createElement('a');
      link.href = url;
      link.download = 'tachyron-worker-diagnostics.json';
      try {
        link.click();
      } finally {
        setTimeout(() => URL.revokeObjectURL(url), 0);
      }
    } catch (cause) {
      if (!request.signal.aborted)
        setError(
          cause instanceof ApiError && cause.status === 404
            ? 'The server no longer retains this run. Use the local CLI if its receipts are available.'
            : 'Could not download diagnostics. Check the local server and retry.',
        );
    } finally {
      owner.current = null;
      if (!request.signal.aborted) setLoading(false);
    }
  }

  return (
    <div className="monitor-status">
      <button type="button" onClick={() => void download()} disabled={loading}>
        {loading ? 'Preparing diagnostics…' : 'Download diagnostics'}
      </button>
      {error && (
        <p role="alert" className="monitor-notice">
          {error}
        </p>
      )}
    </div>
  );
}
