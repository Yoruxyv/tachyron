import { workers, type WorkerCount } from '@/api/contracts';
import type { OperationMode } from '@/api/operations';
import Select from '@/components/Select';

import type { useOperationalExecution } from './useOperationalExecution';

/** Benchmark and operational modes supported by the workspace form. */
export type ExecutionMode = 'benchmark' | OperationMode;

const modes = [
  { value: 'benchmark', label: 'Benchmark' },
  { value: 'manual', label: 'Manual' },
  { value: 'adaptive', label: 'Adaptive (experimental)' },
  { value: 'full-calibration', label: 'Calibrate full workload' },
  { value: 'reuse', label: 'Reuse calibration' },
] as const;

const capacities = workers.map((count) => ({
  value: String(count),
  label: count === 1 ? '1 worker' : `${count} workers`,
}));

/**
 * Render the execution mode selector with availability and locking.
 *
 * @param props - Inputs for this view or operation.
 * @param props.id - Stable identifier of the selected or retained entity.
 * @param props.mode - Selected benchmark or operational execution mode.
 * @param props.disabled - Whether the caller has blocked this interaction.
 * @param props.select - Callback that selects a retained record or configuration for inspection.
 * @returns The rendered view for the current inputs.
 */
export function ModeField({
  id,
  mode,
  disabled,
  select,
}: {
  readonly id: string;
  readonly mode: ExecutionMode;
  readonly disabled: boolean;
  readonly select: (mode: ExecutionMode) => void;
}) {
  return (
    <div className="form-field" data-tour-target="mode">
      <label htmlFor={id}>Execution mode</label>
      <Select
        id={id}
        label="Execution mode"
        value={mode}
        options={modes}
        disabled={disabled}
        onChange={(value) => {
          const option = modes.find((entry) => entry.value === value);
          if (option) select(option.value);
        }}
      />
    </div>
  );
}

/**
 * Render the explicit worker count control for Manual execution.
 *
 * @param props - Inputs for this view or operation.
 * @param props.id - Stable identifier of the selected or retained entity.
 * @param props.count - Number of items or requested process workers for this configuration.
 * @param props.disabled - Whether the caller has blocked this interaction.
 * @param props.select - Callback that selects a retained record or configuration for inspection.
 * @returns The rendered view for the current inputs.
 */
export function ManualWorkers({
  id,
  count,
  disabled,
  select,
}: {
  readonly id: string;
  readonly count: WorkerCount;
  readonly disabled: boolean;
  readonly select: (count: WorkerCount) => void;
}) {
  return (
    <div className="form-field">
      <label htmlFor={id}>Worker count</label>
      <Select
        id={id}
        label="Worker count"
        value={String(count)}
        options={capacities}
        disabled={disabled}
        onChange={(value) => {
          const worker = workers.find((entry) => String(entry) === value);
          if (worker !== undefined) select(worker);
        }}
      />
    </div>
  );
}

/**
 * Surface submission and reconciliation messages alongside the monitor.
 *
 * @param props - Inputs for this view or operation.
 * @param props.execution - Operational admission state and recovery actions.
 * @returns Admission feedback when operator attention is needed.
 */
export function OperationStatus({
  execution,
}: {
  readonly execution: ReturnType<typeof useOperationalExecution>;
}) {
  const { sending, uncertain, error, clearUncertainty } = execution;
  if (!sending && !uncertain && !error) return null;
  return (
    <div className="card stack">
      {sending && <output>Submitting operation…</output>}
      {uncertain && (
        <div className="notice">
          <p role="alert">
            The server may have accepted this operation. Check the local server
            before submitting again. Use Browse retained runs to check for the
            operation.
          </p>
          <button type="button" onClick={clearUncertainty}>
            Allow a new submission
          </button>
        </div>
      )}
      {error && (
        <p className="notice" role="alert">
          {error}
        </p>
      )}
    </div>
  );
}
