import { useState } from 'react';
import {
  getDistributedFile,
  type DistributedSummary as Snapshot,
} from '@/api/distributed';
import { measured, unavailable } from './formatMeasurement';
import { useRequestOwner } from './useRequestOwner';
import { EvidenceTable } from './EvidenceTable';

export function Results({
  snapshot,
  token,
}: {
  readonly snapshot: Snapshot;
  readonly token: string;
}) {
  const [notice, setNotice] = useState('');
  const owner = useRequestOwner();
  async function download(path: string, name: string) {
    const controller = owner.current;
    if (!controller) return;
    try {
      const data = await getDistributedFile(path, token, controller.signal);
      const url = URL.createObjectURL(data);
      const link = document.createElement('a');
      link.href = url;
      link.download = name;
      link.click();
      window.setTimeout(() => URL.revokeObjectURL(url), 1000);
      setNotice('Download verified by the API.');
    } catch {
      if (!controller.signal.aborted)
        setNotice('The requested evidence could not be verified or read.');
    }
  }
  return (
    <section className="card distributed-panel">
      <div className="panel-heading">
        <h2>Observed task outcomes</h2>
        <button
          type="button"
          onClick={() =>
            void download('/evidence', 'tachyron-distributed-v1.json')
          }
        >
          Export evidence
        </button>
      </div>
      {snapshot.rows.length > 0 && (
        <ul
          className="diagnostic-results"
          aria-label="Latest observed task outcomes"
        >
          {snapshot.rows
            .slice(-4)
            .reverse()
            .map((row) => (
              <li key={`${row.workload}/${row.ordinal}`}>
                <span>
                  <strong>Task {row.ordinal}</strong>
                  <small>
                    {row.state} · attempt {row.attempt}
                    {row.worker ? ` · ${row.worker}` : ''}
                  </small>
                </span>
                {row.state === 'succeeded' && (
                  <button
                    type="button"
                    aria-label={`Verify and download task ${row.ordinal} from ${row.workload}`}
                    onClick={() =>
                      void download(
                        `/results/${row.workload}/${row.ordinal}`,
                        `${row.workload}-${row.ordinal}.png`,
                      )
                    }
                  >
                    Verify &amp; download
                  </button>
                )}
              </li>
            ))}
        </ul>
      )}
      {snapshot.rows.length ? (
        <details>
          <summary>
            All observed rows, IDs and result digests ({snapshot.rows.length})
          </summary>
          <EvidenceTable label="Observed task outcomes">
            <table>
              <thead>
                <tr>
                  <th>Task</th>
                  <th>Outcome</th>
                  <th>Attempt</th>
                  <th>Worker</th>
                  <th>Committed reference</th>
                  <th>Result</th>
                </tr>
              </thead>
              <tbody>
                {snapshot.rows.map((row) => (
                  <tr key={`${row.workload}/${row.ordinal}`}>
                    <th scope="row" title={row.workload}>
                      {row.workload} / {row.ordinal}
                    </th>
                    <td>{row.state}</td>
                    <td>{row.attempt}</td>
                    <td>{row.worker || unavailable}</td>
                    <td>
                      {row.digest ? (
                        <code title={row.digest}>
                          {row.digest} · {measured(row.size, ' B')}
                        </code>
                      ) : (
                        unavailable
                      )}
                    </td>
                    <td>
                      {row.state === 'succeeded' && (
                        <button
                          type="button"
                          aria-label={`Verify and download task ${row.ordinal} from ${row.workload}`}
                          onClick={() =>
                            void download(
                              `/results/${row.workload}/${row.ordinal}`,
                              `${row.workload}-${row.ordinal}.png`,
                            )
                          }
                        >
                          Verify &amp; download
                        </button>
                      )}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </EvidenceTable>
        </details>
      ) : (
        <p>No task rows have been observed.</p>
      )}
      {notice && <output aria-live="polite">{notice}</output>}
    </section>
  );
}
