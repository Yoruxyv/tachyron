import { useRef, useState, type SubmitEvent } from 'react';

import { isRunId } from '@/api/operations';
import Icon from '@/components/Icon';
import { timestamp } from '@/lib/format';

import OperationCancellation from './OperationCancellation';
import OperationDetails, { OperationPhase } from './OperationDetails';
import OperationDiagnostics from './OperationDiagnostics';
import RetainedRuns from './RetainedRuns';
import {
  useOperationMonitor,
  type OperationalState,
} from './useOperationMonitor';
import './live-worker-monitor.css';

const connectionLabels = {
  connecting: 'Connecting',
  live: 'Live',
  stale: 'Reconnecting',
  unavailable: 'Unavailable',
  terminal: 'Terminal snapshot',
};

const modeLabels = {
  manual: 'Manual',
  adaptive: 'Adaptive',
  reuse: 'Reused calibration',
};

/** Recorded calibration choice available to the Reuse control. */
type ReuseSelection = (id: string, dataset: string) => void;

const runLabels = {
  QUEUED: 'Queued',
  RUNNING: 'Running',
  COMPLETED: 'Completed',
  FAILED: 'Failed',
  CANCELLED: 'Cancelled',
  UNCONFIRMED: 'Outcome unconfirmed',
};

/**
 * Monitor one run identity and render its supported observations and actions.
 *
 * @param props - Inputs for this view or operation.
 * @param props.runId - Operational run identifier for admission recovery or monitoring.
 * @param props.onState - Callback notified of an observed run state or unavailability.
 * @param props.owned - Cancellation or identity state owned by this request attempt.
 * @param props.onReuse - Callback invoked for reuse.
 * @param props.reuseDisabled - Reason Reuse is unavailable or a flag disabling that control.
 * @returns The rendered view for the current inputs.
 */
function AttachedRun({
  runId,
  onState,
  owned,
  onReuse,
  reuseDisabled,
}: {
  readonly runId: string;
  readonly onState: ((id: string, state: OperationalState) => void) | undefined;
  readonly owned: boolean;
  readonly onReuse: ReuseSelection | undefined;
  readonly reuseDisabled: boolean;
}) {
  const { snapshot, connection, message, animateAfter, retry } =
    useOperationMonitor(runId, onState);
  const reusable =
    snapshot?.mode === 'adaptive' &&
    snapshot.state === 'COMPLETED' &&
    snapshot.selection?.fallback === false &&
    snapshot.dataset_id;
  return (
    <>
      <div className="monitor-status">
        <output className="monitor-connection" data-connection={connection}>
          {connectionLabels[connection]}
          {snapshot && ` · ${runLabels[snapshot.state]}`}
        </output>
        {snapshot && (
          <p>
            {modeLabels[snapshot.mode]} ·{' '}
            <OperationPhase phase={snapshot.phase} />
            {snapshot.dataset_id && ` · ${snapshot.dataset_id}`}
          </p>
        )}
        {connection === 'unavailable' && (
          <button type="button" onClick={retry}>
            Retry connection
          </button>
        )}
      </div>
      {snapshot?.source_calibration_id && (
        <p className="monitor-run-id">
          Source calibration <code>{snapshot.source_calibration_id}</code>
        </p>
      )}
      {reusable && onReuse && (
        <div className="monitor-status">
          <button
            type="button"
            disabled={reuseDisabled}
            onClick={() => onReuse(runId, reusable)}
          >
            Reuse this selection
          </button>
        </div>
      )}
      {owned && snapshot && (
        <OperationCancellation
          snapshot={snapshot}
          live={connection === 'live'}
        />
      )}
      {snapshot && <OperationDiagnostics runId={runId} />}
      {message && <output className="monitor-notice">{message}</output>}
      {snapshot && (
        <OperationDetails
          snapshot={snapshot}
          animateAfter={animateAfter}
          stale={connection === 'stale' || connection === 'unavailable'}
        />
      )}
    </>
  );
}

/**
 * Present the attached run identifier and its copy control.
 *
 * @param props - Inputs for this view or operation.
 * @param props.runId - Operational run identifier for admission recovery or monitoring.
 * @returns The rendered view for the current inputs.
 */
function RunIdentity({ runId }: { readonly runId: string }) {
  const [feedback, setFeedback] = useState('');

  /** Copy the run identifier when browser clipboard access is available. */
  async function copy() {
    try {
      await navigator.clipboard.writeText(runId);
      setFeedback('Run ID copied.');
    } catch {
      setFeedback('Clipboard unavailable. Select the run ID to copy it.');
    }
  }

  return (
    <div className="monitor-run-id">
      <span>Monitoring</span> <code>{runId}</code>
      <button type="button" onClick={() => void copy()}>
        Copy run ID
      </button>
      <output>{feedback}</output>
    </div>
  );
}

/** Operational submission state, dataset context, and callbacks for the monitor. */
interface Props {
  readonly acceptedRunId?: string | null;
  readonly locked?: boolean;
  readonly onReuse?: ReuseSelection | undefined;
  readonly reuseDisabled?: boolean;
  readonly onState?: (id: string, state: OperationalState) => void;
}

/**
 * Follow an accepted run or attach to an existing one for observation.
 * @param props - Inputs for this view or operation.
 * @param props.acceptedRunId - Identifier confirmed by the backend when admission succeeds.
 * @param props.locked - Whether current workload ownership disables editing.
 * @param props.onState - Callback notified of an observed run state or unavailability.
 * @param props.onReuse - Callback invoked for reuse.
 * @param props.reuseDisabled - Reason Reuse is unavailable or a flag disabling that control.
 * @returns The rendered view for the current inputs.
 */
export default function LiveWorkerMonitor({
  acceptedRunId = null,
  locked = false,
  onState,
  onReuse,
  reuseDisabled = false,
}: Props) {
  const input = useRef<HTMLInputElement>(null);
  const [draft, setDraft] = useState('');
  const [runId, setRunId] = useState<string | null>(acceptedRunId);
  const [invalid, setInvalid] = useState(false);
  const normalized = draft.trim().toLowerCase();

  /**
   * Validate a run identifier before attaching to its snapshot stream.
   *
   * @param event - Lifecycle observation or browser event being handled.
   */
  function attach(event: SubmitEvent<HTMLFormElement>) {
    event.preventDefault();
    if (locked) return;
    if (!isRunId(normalized)) {
      setInvalid(true);
      return;
    }
    setInvalid(false);
    setRunId(normalized);
  }

  return (
    <section
      id="live-worker-monitor"
      tabIndex={-1}
      className="card live-worker-monitor"
      aria-labelledby="live-worker-monitor-heading"
    >
      <header className="monitor-heading">
        <div className="monitor-heading-icon">
          <Icon name="cpu" />
        </div>
        <div>
          <h2 id="live-worker-monitor-heading">Live Worker Monitor</h2>
          <p>Runs started here attach automatically.</p>
        </div>
      </header>
      {!locked && (
        <RetainedRuns
          current={runId}
          onAttach={setRunId}
          describe={(run) =>
            `${modeLabels[run.mode]} · ${runLabels[run.state]} · ${run.dataset_id ?? 'Dataset unavailable'} · ${timestamp(run.admitted_at)} · ${run.run_id.slice(0, 8)}`
          }
        />
      )}
      {!locked && (
        <details className="monitor-attach-options">
          <summary className="disclosure-summary">
            Advanced · attach by run ID
          </summary>
          <form className="monitor-attach" onSubmit={attach} noValidate>
            <label htmlFor="monitor-run-id">Operational run ID</label>
            <div className="monitor-attach-actions">
              <input
                id="monitor-run-id"
                ref={input}
                type="text"
                autoCapitalize="none"
                value={draft}
                autoComplete="off"
                spellCheck={false}
                aria-invalid={invalid}
                aria-describedby={invalid ? 'monitor-invalid-id' : undefined}
                onChange={(event) => {
                  setDraft(event.target.value);
                  setInvalid(false);
                }}
              />
              <button
                type="submit"
                disabled={runId !== null && runId === normalized}
              >
                Attach
              </button>
              {runId && (
                <button
                  type="button"
                  onClick={() => {
                    setRunId(null);
                    input.current?.focus();
                  }}
                >
                  Detach
                </button>
              )}
            </div>
            {invalid && (
              <p
                className="monitor-notice"
                role="alert"
                id="monitor-invalid-id"
              >
                Enter a valid run ID in UUID format.
              </p>
            )}
          </form>
        </details>
      )}
      {runId && (
        <div className="monitor-attached">
          <RunIdentity key={`identity-${runId}`} runId={runId} />
          <AttachedRun
            key={runId}
            runId={runId}
            owned={runId === acceptedRunId}
            onState={runId === acceptedRunId ? onState : undefined}
            onReuse={onReuse}
            reuseDisabled={reuseDisabled}
          />
        </div>
      )}
    </section>
  );
}
