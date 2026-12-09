import { useCallback, useEffect, useState } from 'react';

import {
  getDistributed,
  type DistributedSummary as Snapshot,
} from '@/api/distributed';
import Select from '@/components/Select';
import { deploymentGuide } from '@/features/quick-start/steps';
import {
  diagnosticHref,
  diagnosticIds,
  diagnosticViews,
  type DiagnosticView,
} from '@/components/distributedNavigation';

import { CassandraPanel } from './CassandraPanel';
import { ClusterControls } from './ClusterControls';
import { MatchedPerformancePanel } from './MatchedPerformancePanel';
import { LatencyTable, NodeResources } from './MeasurementTables';
import { ObservedRates } from './ObservedRates';
import { OperatorAccess } from './OperatorAccess';
import { RecoveryPanel } from './RecoveryPanel';
import { Results } from './Results';
import { StreamPanel } from './StreamPanel';
import { TopologyPanel } from './TopologyPanel';
import { WorkersPanel } from './WorkersPanel';
import { EvidenceScope, WorkloadOverview } from './WorkloadOverview';
import './distributed.css';

type OnCredential = (token: string, replaced?: boolean) => void;

/** Hand focus to the persistent route heading before its active controls unmount. */
function preserveOperatorFocus() {
  if (document.getElementById('main-content')?.contains(document.activeElement))
    document.getElementById('workspace-heading')?.focus();
}

function useCluster(token: string, changeCredential: OnCredential) {
  const [snapshot, setSnapshot] = useState<Snapshot | null | 'locked'>();
  const [lost, setLost] = useState(false);

  useEffect(() => {
    const controller = new AbortController();
    let next: number | undefined;
    let deployment: string | null = null;
    let profile: Snapshot['mode'] | undefined;

    async function poll() {
      let keepPolling = true;
      try {
        const sample = await getDistributed(token, controller.signal);
        if (controller.signal.aborted) return;
        if (sample === 'locked') keepPolling = false;
        if (profile && (sample === 'locked' || sample === null))
          preserveOperatorFocus();
        if (sample && sample !== 'locked') {
          const identity = sample.deployment ?? sample.streamDeployment;
          if (
            (profile && sample.mode !== profile) ||
            (deployment && identity && deployment !== identity)
          ) {
            keepPolling = false;
            changeCredential('', true);
            return;
          }
          deployment = identity ?? deployment;
          profile = sample.mode;
        }
        setSnapshot(sample);
        setLost(false);
      } catch {
        if (!controller.signal.aborted) setLost(true);
      } finally {
        if (!controller.signal.aborted && keepPolling)
          next = window.setTimeout(() => void poll(), 2000);
      }
    }

    void poll();
    return () => {
      controller.abort();
      window.clearTimeout(next);
    };
  }, [changeCredential, token]);
  return { snapshot, lost };
}

function DiagnosticNavigation({
  view,
  mode,
}: {
  readonly view: DiagnosticView;
  readonly mode: Snapshot['mode'];
}) {
  const choices = diagnosticIds.filter(
    (id) => id !== 'stream' || mode === 'stream',
  );
  return (
    <nav className="diagnostic-navigation" aria-label="Distributed diagnostics">
      <div className="diagnostic-links">
        {choices.map((id) => (
          <a
            key={id}
            href={diagnosticHref(id)}
            aria-current={id === view ? 'page' : undefined}
          >
            {diagnosticViews[id]}
          </a>
        ))}
      </div>
      <div className="diagnostic-picker">
        <Select
          label="Diagnostic view"
          value={view}
          options={choices.map((id) => ({
            value: id,
            label: diagnosticViews[id],
          }))}
          placeholder="Choose a diagnostic"
          onChange={(id) => {
            window.location.hash = 'cluster/' + id;
          }}
        />
      </div>
    </nav>
  );
}

function Infrastructure({
  snapshot,
  lost,
}: {
  readonly snapshot: Snapshot;
  readonly lost: boolean;
}) {
  const topology = snapshot.topology;
  return (
    <>
      {topology ? (
        <TopologyPanel topology={topology} lost={lost} />
      ) : (
        <section className="card distributed-panel">
          <h2>Deployment topology</h2>
          <p>
            {snapshot.storageNodes} Cassandra nodes configured. Operator
            container observations are unavailable.
          </p>
        </section>
      )}
      {!lost && (
        <NodeResources
          nodes={topology?.resources ?? snapshot.nodes}
          lifetimeBound={Boolean(topology)}
        />
      )}
      <section className="card distributed-panel">
        <h2>Deployment management</h2>
        <p>
          Use the local operator environment to manage services and refresh
          Docker observations.
        </p>
      </section>
    </>
  );
}

function Diagnostics({
  view,
  snapshot,
  token,
  lost,
}: {
  readonly view: DiagnosticView;
  readonly snapshot: Snapshot;
  readonly token: string;
  readonly lost: boolean;
}) {
  switch (view) {
    case 'infrastructure':
      return <Infrastructure snapshot={snapshot} lost={lost} />;
    case 'workers':
      return <WorkersPanel snapshot={snapshot} lost={lost} />;
    case 'storage':
      return snapshot.cassandra ? (
        <CassandraPanel diagnostics={snapshot.cassandra} lost={lost} />
      ) : (
        <p>Cassandra operator evidence is unavailable.</p>
      );
    case 'stream':
      return snapshot.mode === 'stream' ? (
        <StreamPanel snapshot={snapshot} token={token} lost={lost} />
      ) : (
        <section className="card distributed-panel">
          <h2>Stream is unavailable in the batch profile</h2>
          <a className="diagnostic-action" href={diagnosticHref('overview')}>
            Return to workload overview
          </a>
        </section>
      );
    case 'recovery':
      return (
        <>
          <RecoveryPanel snapshot={snapshot} token={token} lost={lost} />
          <a className="diagnostic-action" href={diagnosticHref('overview')}>
            Inspect committed results and export evidence
          </a>
        </>
      );
    case 'performance':
      return (
        <>
          <MatchedPerformancePanel token={token} lost={lost} />
          <ObservedRates snapshot={snapshot} />
          <LatencyTable latencies={snapshot.latencies} />
        </>
      );
    case 'overview':
      return <Results snapshot={snapshot} token={token} />;
  }
}

function SessionViews({
  view,
  snapshot,
  token,
  lost,
  lock,
}: {
  readonly view: DiagnosticView;
  readonly snapshot: Snapshot;
  readonly token: string;
  readonly lost: boolean;
  readonly lock: () => void;
}) {
  const controlsVisible =
    (view === 'overview' && snapshot.mode === 'batch') ||
    (view === 'stream' && snapshot.mode === 'stream');
  return (
    <div className="stack distributed-workspace">
      <DiagnosticNavigation view={view} mode={snapshot.mode} />
      {lost && (
        <output className="notice">
          Connection unavailable. The values below are from the last received
          observation.
        </output>
      )}
      <EvidenceScope snapshot={snapshot} lost={lost} lock={lock} />
      {view === 'overview' && <WorkloadOverview snapshot={snapshot} />}
      <div hidden={!controlsVisible}>
        <ClusterControls snapshot={snapshot} canControl={!lost} token={token} />
      </div>
      <Diagnostics view={view} snapshot={snapshot} token={token} lost={lost} />
    </div>
  );
}

function OperatorWorkspace({
  view,
  token,
  replaced,
  changeCredential,
}: {
  readonly view: DiagnosticView;
  readonly token: string;
  readonly replaced: boolean;
  readonly changeCredential: OnCredential;
}) {
  const { snapshot, lost } = useCluster(token, changeCredential);
  if (snapshot === 'locked')
    return (
      <OperatorAccess
        enter={changeCredential}
        rejected={Boolean(token)}
        replaced={replaced}
      />
    );
  if (!snapshot) {
    let title = 'Connecting to distributed API';
    if (snapshot === null) title = 'Distributed preview is disabled';
    if (lost) title = 'Distributed API unavailable';
    return (
      <section className="card distributed-panel">
        <h2>{title}</h2>
        <p>
          {snapshot === null
            ? 'Enable the distributed observability profile on the local server to open this workspace.'
            : 'The dashboard checks the operator API for an observation.'}
        </p>
        {snapshot === null && (
          <a
            className="diagnostic-action"
            href={deploymentGuide.href}
            target="_blank"
            rel="noreferrer"
          >
            {deploymentGuide.label}
          </a>
        )}
      </section>
    );
  }
  return (
    <SessionViews
      key={snapshot.scope}
      view={view}
      snapshot={snapshot}
      token={token}
      lost={lost}
      lock={() => changeCredential('')}
    />
  );
}

/** Keep one authenticated observer across all diagnostic destinations. */
export default function DistributedWorkspace({
  view = 'overview',
  initialOperatorToken = '',
  rememberOperatorToken,
}: {
  readonly view?: DiagnosticView;
  readonly initialOperatorToken?: string;
  readonly rememberOperatorToken?: (token: string) => void;
}) {
  const [credential, setCredential] = useState({
    token: initialOperatorToken,
    revision: 0,
    replaced: false,
  });
  const changeCredential = useCallback<OnCredential>(
    (token, replaced = false) => {
      preserveOperatorFocus();
      rememberOperatorToken?.(token);
      setCredential((prior) => ({
        token,
        replaced,
        revision: prior.revision + 1,
      }));
    },
    [rememberOperatorToken],
  );
  return (
    <OperatorWorkspace
      key={credential.revision}
      view={view}
      token={credential.token}
      replaced={credential.replaced}
      changeCredential={changeCredential}
    />
  );
}
