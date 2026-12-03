import type { View } from '@/components/useNavigation';

import type { useCatalog } from '@/features/datasets/hooks/useCatalog';
import type { useJob } from '@/features/benchmarks/hooks/useJob';

/** Selected workload information and workspace notices used by the benchmark form. */
interface Props {
  readonly catalog: ReturnType<typeof useCatalog>;
  readonly execution: ReturnType<typeof useJob>;
  readonly active: boolean;
  readonly view: View;
  readonly jobVerified: boolean;
}

/**
 * Display request, recovery, and dataset notices near the benchmark controls.
 *
 * @param props - Inputs for this view or operation.
 * @param props.catalog - Dataset catalog state and actions owned by the catalog hook.
 * @param props.execution - Benchmark request state and actions owned by the job hook.
 * @param props.active - Whether a benchmark still owns the workspace configuration.
 * @param props.view - Current workspace destination selected by routing.
 * @param props.jobVerified - Whether the current job response is verified against recent connectivity evidence.
 * @returns The rendered view for the current inputs.
 */
export default function BenchmarkNotices({
  catalog,
  execution,
  active,
  view,
  jobVerified,
}: Props) {
  let jobStatus = execution.error;
  if (active)
    jobStatus = jobVerified
      ? (execution.job?.state ?? '')
      : 'Saved experiment status unverified';
  return (
    <>
      <JobNotices execution={execution} view={view} />
      <DatasetAvailability catalog={catalog} />
      {(active || execution.error) &&
        !execution.pending &&
        view !== 'experiments' && (
          <output className="request-error">
            {jobStatus}
            {' · '}
            <a href="#experiments">
              {active ? 'View job progress' : 'Review experiment'}
            </a>
          </output>
        )}
    </>
  );
}

/**
 * Keep transport recovery distinct from acceptance and durable job state.
 * @param props - Inputs for this view or operation.
 * @param props.execution - Benchmark request state and actions owned by the job hook.
 * @param props.view - Current workspace destination selected by routing.
 * @returns The rendered view for the current inputs.
 */
function JobNotices({ execution, view }: Pick<Props, 'execution' | 'view'>) {
  return (
    <>
      {execution.storageWarning && (
        <p className="notice" role="alert">
          {execution.storageWarning}
        </p>
      )}
      {execution.pending && view !== 'experiments' && (
        <p className="request-error">
          Submission acceptance is unconfirmed.{' '}
          <a href="#experiments">Review submission</a>
        </p>
      )}
    </>
  );
}

/**
 * Explain why the current dataset selection cannot start work.
 *
 * @param props - Inputs for this view or operation.
 * @param props.catalog - Dataset catalog state and actions owned by the catalog hook.
 * @returns The rendered view for the current inputs.
 */
function DatasetAvailability({ catalog }: Pick<Props, 'catalog'>) {
  if (catalog.loading && !catalog.error && catalog.verifiedAt === 0)
    return <output>Loading registered datasets…</output>;
  if (catalog.error || catalog.datasets.length !== 0) return null;

  return (
    <p className="notice">
      No datasets registered. Import an image folder through Experiments, or
      configure TACHYRON_DATASETS on the local server.{' '}
      <button type="button" onClick={catalog.reload} disabled={catalog.loading}>
        Retry datasets
      </button>
    </p>
  );
}
