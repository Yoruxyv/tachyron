import { useEffect, useState } from 'react';

import BenchmarkNotices from '@/app/BenchmarkNotices';
import BenchmarkWorkspace from '@/app/BenchmarkWorkspace';
import type { useWorkspace } from '@/app/useWorkspace';
import type { View } from '@/components/useNavigation';
import { workspaceScrollPane } from '@/components/workspaceScroll';
import DatasetFolderPicker from '@/features/datasets/components/DatasetFolderPicker';
import DatasetImport from '@/features/datasets/components/DatasetImport';
import ApiNotifications from '@/features/diagnostics/ApiNotifications';
import './standalone.css';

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
    const pane = workspaceScrollPane();
    const update = () => setScrolled((pane?.scrollTop ?? 0) >= 360);
    pane?.addEventListener('scroll', update, { passive: true });
    update();
    return () => pane?.removeEventListener('scroll', update);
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

/** Own the standalone content shared by normal navigation and Quick Start. */
export default function StandaloneWorkspace({
  workspace,
  tourView,
}: {
  readonly workspace: ReturnType<typeof useWorkspace>;
  readonly tourView: View | undefined;
}) {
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
    backToTop,
  } = workspace;

  return (
    <div className="stack standalone-workspace">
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
  );
}
