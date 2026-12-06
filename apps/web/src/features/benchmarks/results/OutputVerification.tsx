import type { HistoryDetail, VerificationRecord } from '@/api/contracts';
import { configurationLabel } from './chartData';

/**
 * Format decoded-output coverage while preserving unavailable batch evidence.
 *
 * @param record - Decoded or retained record to validate or display.
 * @param inputCount - Number of inputs in the frozen benchmark workload.
 */
function coverage(record: VerificationRecord, inputCount: number) {
  if (!record.parity) return 'Unavailable';
  return `${record.parity.verified} / ${inputCount}`;
}

/**
 * Present retained parity evidence and the checks that were actually performed.
 *
 * @param props - Inputs for this view or operation.
 * @param props.detail - Retained detail for the selected benchmark, when available.
 * @returns The rendered view for the current inputs.
 */
export default function OutputVerification({
  detail,
}: {
  readonly detail: HistoryDetail;
}) {
  const { job, result } = detail;
  if (!job.request.include_sequential) return null;
  const records = result?.experiment.verification ?? [];
  const reference = records[0]?.parity;
  const matched = records
    .slice(1)
    .reduce((count, record) => count + (record.parity?.verified ?? 0), 0);
  const planned = (job.total_batches - 1) * job.input_count;
  const comparisonObserved = records.slice(1).some((record) => record.parity);
  const issues = records.reduce(
    (count, record) => count + (record.parity?.issues.length ?? 0),
    0,
  );
  const unexpected = records.some((record) => record.parity?.unexpected_output);
  return (
    <section
      className="card results-table output-verification"
      aria-label="Output verification"
    >
      <h2>Output verification</h2>
      <p>
        Sequential reference:{' '}
        {reference
          ? `${reference.verified} / ${job.input_count} outputs checked`
          : 'unavailable'}
        .{' '}
        {comparisonObserved
          ? `${matched.toLocaleString('en-US')} / ${planned.toLocaleString('en-US')} planned comparisons matched.`
          : 'Comparison coverage unavailable.'}
      </p>
      <p className="fine-print">
        Checks include completed warm-ups and measured batches and run outside
        processing time.
        {issues > 0 &&
          ` ${issues} outputs had missing results, failed processing, invalid files, or different pixels.`}
        {unexpected && ' Unexpected outputs were observed.'}
      </p>
      {records.length > 0 && (
        <details>
          <summary className="disclosure-summary">
            Verification by batch
          </summary>
          <div className="table-scroll">
            <table>
              <thead>
                <tr>
                  <th scope="col">Execution</th>
                  <th scope="col">Round</th>
                  <th scope="col">Verified / expected</th>
                </tr>
              </thead>
              <tbody>
                {records.map((record, index) => (
                  <tr key={`${record.workers}-${record.repetition}`}>
                    <th scope="row">{configurationLabel(record.workers)}</th>
                    <td>
                      {index === 0
                        ? 'Reference warm-up'
                        : record.repetition || 'Warm-up'}
                    </td>
                    <td>{coverage(record, job.input_count)}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </details>
      )}
    </section>
  );
}
