import { operationLabels, type HistoryDetail } from '@/api/contracts';
import { comparisonHref } from '@/components/useNavigation';
import { timestamp } from '@/lib/format';

/** Identify the saved run that supplied the displayed measurements. */
export default function ComparisonContext({
  detail,
  datasetName,
}: {
  readonly detail: HistoryDetail;
  readonly datasetName: string;
}) {
  const { job, result } = detail;
  const environment = result?.experiment.context.environment;
  return (
    <section
      className="standalone-context displayed-comparison"
      aria-label="Displayed comparison"
    >
      <div>
        <h2>{datasetName}</h2>
        <p>
          {operationLabels[job.request.operation]} · {job.input_count} images ·{' '}
          {job.request.width} × {job.request.height} px
        </p>
        <p>
          {environment?.cpu_model && <>{environment.cpu_model} · </>}Saved{' '}
          {timestamp(job.created_at)}
        </p>
      </div>
      <div className="standalone-context-action">
        <span className={`state ${job.state.toLowerCase()}`}>{job.state}</span>
        <a className="standalone-evidence-link" href={comparisonHref(job.id)}>
          Inspect comparison
        </a>
      </div>
    </section>
  );
}
