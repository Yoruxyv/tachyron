import { lazy, Suspense } from 'react';

import StandaloneWorkspace from '@/app/StandaloneWorkspace';
import { useWorkspace } from '@/app/useWorkspace';
import Shell from '@/components/Shell';
import WorkspaceStatus from '@/features/diagnostics/WorkspaceStatus';
import QuickStart from '@/features/quick-start/QuickStart';
import { useQuickStart } from '@/features/quick-start/useQuickStart';

const DistributedWorkspace = lazy(
  () => import('@/features/distributed/DistributedWorkspace'),
);

/** Compose the dashboard shell, quick start, and active workspace. */
export default function App() {
  const workspace = useWorkspace();
  const {
    view,
    workerResults,
    diagnostic,
    navigate,
    catalog,
    health,
    datasetId,
    selectDataset,
    configurationLocked,
    confirmedActive,
  } = workspace;
  const tour = useQuickStart();
  const tourView = tour.previewView;
  const activeView = tourView ?? view;

  return (
    <Shell
      view={activeView}
      routeView={view}
      workerResults={workerResults && activeView === view}
      diagnostic={diagnostic}
      navigate={navigate}
      active={confirmedActive}
      datasets={catalog.datasets}
      datasetId={datasetId}
      selectDataset={selectDataset}
      configurationLocked={configurationLocked}
      workspaceStatus={<WorkspaceStatus health={health} />}
      openQuickStart={tour.replay}
    >
      {activeView === 'distributed' ? (
        <Suspense fallback={<output>Loading distributed workspace…</output>}>
          <DistributedWorkspace view={diagnostic ?? 'overview'} />
        </Suspense>
      ) : (
        <StandaloneWorkspace workspace={workspace} tourView={tourView} />
      )}
      {tour.index !== null && <QuickStart tour={tour} />}
    </Shell>
  );
}
