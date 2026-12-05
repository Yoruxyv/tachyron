import { lazy, Suspense, useEffect, useState } from 'react';

import Shell from '@/components/Shell';
import BenchmarkNotices from '@/app/BenchmarkNotices';
import BenchmarkWorkspace from '@/app/BenchmarkWorkspace';
import WorkspaceStatus from '@/features/diagnostics/WorkspaceStatus';
import ApiNotifications from '@/features/diagnostics/ApiNotifications';
import { useWorkspace } from '@/app/useWorkspace';
import DatasetImport from '@/features/datasets/components/DatasetImport';
import DatasetFolderPicker from '@/features/datasets/components/DatasetFolderPicker';
import QuickStart from '@/features/quick-start/QuickStart';
import { useQuickStart } from '@/features/quick-start/useQuickStart';

const DistributedWorkspace = lazy(
  () => import('@/features/distributed/DistributedWorkspace'),
);

/** Keep guidance specific to benchmarks and offer a return action on long views. */
function WorkspaceFooter({
  showMethodology,
  backToTop,
}: {
  readonly showMethodology: boolean;
  readonly backToTop: () => void;
}) {
  const [scrolled, setScrolled] = useState(false);
  useEffect(() => {
    const update = () => setScrolled(window.scrollY >= 360);
    window.addEventListener('scroll', update, { passive: true });
    update();
    return () => window.removeEventListener('scroll', update);
  }, []);

  if (!showMethodology && !scrolled) return null;
  return (
    <p className="methodology">
      {showMethodology && (
        <span>
          ◉ &nbsp; Single-host process-pool measurements. Independent
          experiments are never pooled into one scaling curve. Unavailable
          metrics are not zero.
        </span>
      )}
      {scrolled && (
        <button type="button" className="back-to-top" onClick={backToTop}>
          Back to top ↑
        </button>
      )}
    </p>
  );
}

/**
 * Compose the dashboard shell, routing state, and workspace feature owners.
 *
 * @returns The rendered view for the current inputs.
 */
export default function App() {
  const {
    view,
    workerResults,
    comparisonId,
    navigate,
    catalog,
    importer,
    execution,
    history,
    health,
    selected,
    selectWorker,
    datasetId,
    selectDataset,
    active,
    configurationLocked,
    jobVerified,
    confirmedActive,
    backToTop,
  } = useWorkspace();
  const tour = useQuickStart();
  const tourView = tour.step?.view;

  return (
    <Shell
      view={tourView ?? view}
      workerResults={workerResults && (!tourView || tourView === view)}
      navigate={navigate}
      active={confirmedActive}
      datasets={catalog.datasets}
      datasetId={datasetId}
      selectDataset={selectDataset}
      configurationLocked={configurationLocked}
      workspaceStatus={<WorkspaceStatus health={health} />}
      openQuickStart={tour.replay}
    >
      {(tourView ?? view) === 'distributed' ? (
        <Suspense fallback={<output>Loading distributed workspace…</output>}>
          <DistributedWorkspace />
        </Suspense>
      ) : (
        <div className="stack">
          <ApiNotifications
            health={health}
            catalog={catalog}
            history={history}
            execution={execution}
            importFeedback={importer.feedback}
            importDialogOpen={importer.open}
          />
          <BenchmarkNotices
            catalog={catalog}
            execution={execution}
            active={active}
            view={view}
            jobVerified={jobVerified}
          />
          <BenchmarkWorkspace
            importing={importer.busy}
            importAction={
              <DatasetFolderPicker
                disabled={configurationLocked}
                choose={importer.choose}
              />
            }
            view={view}
            tourView={tourView}
            workerResults={workerResults}
            comparisonId={comparisonId}
            navigate={navigate}
            datasets={catalog.datasets}
            datasetError={catalog.error}
            retryDatasets={catalog.reload}
            execution={execution}
            active={active}
            history={history}
            selected={selected}
            select={selectWorker}
            datasetId={datasetId}
            selectDataset={selectDataset}
            health={health}
            jobVerified={jobVerified}
          />
          {importer.open && (
            <DatasetImport
              importer={importer}
              disabled={configurationLocked && !importer.busy}
            />
          )}
          {importer.busy && !importer.open && (
            <output>
              Dataset import active.{' '}
              <button type="button" onClick={importer.show}>
                Review import
              </button>
            </output>
          )}
          <WorkspaceFooter
            showMethodology={(tourView ?? view) !== 'api'}
            backToTop={backToTop}
          />
        </div>
      )}
      {tour.index !== null && <QuickStart tour={tour} />}
    </Shell>
  );
}
