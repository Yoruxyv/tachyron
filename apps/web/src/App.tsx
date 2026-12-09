import { lazy, Suspense, useState } from 'react';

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
export default function App({
  initialOperatorToken = '',
}: {
  readonly initialOperatorToken?: string;
}) {
  const [operatorToken, setOperatorToken] = useState(initialOperatorToken);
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
  const tour = useQuickStart(operatorToken);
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
          <DistributedWorkspace
            view={diagnostic ?? 'overview'}
            initialOperatorToken={operatorToken}
            rememberOperatorToken={setOperatorToken}
          />
        </Suspense>
      ) : (
        <StandaloneWorkspace workspace={workspace} tourView={tourView} />
      )}
      {tour.index !== null && <QuickStart tour={tour} />}
    </Shell>
  );
}
