import { useId, useState, type ReactNode, type SubmitEvent } from 'react';

import {
  maxCustomConfigurations,
  maxCustomWorkerCount,
  workers,
  type Dataset,
  type RunRequest,
  type WorkerCount,
} from '@/api/contracts';
import Select from '@/components/Select';
import { parseWorkerCounts } from '@/api/decode';
import {
  isRunId,
  type OperationMode,
  type OperationRequest,
} from '@/api/operations';
import {
  ManualWorkers,
  ModeField,
  type ExecutionMode,
} from '@/features/operations/OperationControls';
import type { useOperationalExecution } from '@/features/operations/useOperationalExecution';

import DatasetSelect from '@/features/datasets/components/DatasetSelect';
import WorkerSelector from '../results/WorkerSelector';

// Browser defaults and hints mirror RunRequest; the server validates every submission.
const defaults: Omit<RunRequest, 'dataset_id'> = {
  operation: 'resize-grayscale-v1',
  width: 256,
  height: 256,
  repetitions: 5,
  seed: 2026,
  sampling_interval: 0.1,
  tiny: false,
};
const dimensions = { minimum: 1, maximum: 4096 };
const repetitionsRange = { minimum: 5, tinyMinimum: 1, maximum: 20 };

/** State and actions needed to select and submit a workload mode. */
interface ModeControls {
  readonly value: ExecutionMode;
  readonly select: (mode: ExecutionMode) => void;
  readonly execution: ReturnType<typeof useOperationalExecution>;
  readonly calibrationId: string;
  readonly setCalibrationId: (id: string) => void;
}

/**
 * Validate a user-entered output dimension before request construction.
 *
 * @param value - Raw value or current selection supplied to this operation.
 */
function validDimension(value: number) {
  return (
    Number.isInteger(value) &&
    value >= dimensions.minimum &&
    value <= dimensions.maximum
  );
}

/**
 * Validate the requested number of benchmark measurements.
 *
 * @param request - Current request and its options.
 */
function validRepetitions(request: RunRequest) {
  const minimum = request.tiny
    ? repetitionsRange.tinyMinimum
    : repetitionsRange.minimum;
  return (
    Number.isInteger(request.repetitions) &&
    request.repetitions >= minimum &&
    request.repetitions <= repetitionsRange.maximum
  );
}

/**
 * Resolve the work action label from the selected mode and current state.
 *
 * @param mode - Selected benchmark or operational execution mode.
 * @param pending - Submission awaiting confirmation or the next recovery action.
 */
function submitLabel(mode: ExecutionMode, pending: RunRequest | undefined) {
  if (mode === 'manual') return 'Start manual run';
  if (mode === 'adaptive') return 'Start adaptive run';
  if (mode === 'reuse') return 'Start with reused calibration';
  return pending ? 'Retry same submission' : '▷ Run experiment';
}

/**
 * Check the form fields required for the selected execution mode.
 *
 * @param request - Current request and its options.
 * @param mode - Selected benchmark or operational execution mode.
 * @param dataset - Registered dataset metadata for the current selection.
 */
function configurationIsValid(
  request: RunRequest,
  mode: ExecutionMode,
  dataset: Dataset | undefined,
) {
  if (dataset?.error_code !== null || !dataset.input_count) return false;
  if (mode === 'reuse') return true;
  return (
    validDimension(request.width) &&
    validDimension(request.height) &&
    (mode !== 'benchmark' || validRepetitions(request))
  );
}

/**
 * Build the mode-specific operational payload from admitted form inputs.
 *
 * @param mode - Selected benchmark or operational execution mode.
 * @param props - Inputs for this view or operation.
 * @param props.dataset_id - Registered dataset ID used in the outgoing request.
 * @param props.width - Requested or observed width in pixels.
 * @param props.height - Requested or observed height in pixels.
 * @param workerCount - Process worker count selected for the current configuration.
 * @param calibrationId - Identifier of the source calibration for the Reuse request.
 */
function operationBody(
  mode: OperationMode,
  { dataset_id, width, height }: RunRequest,
  workerCount: WorkerCount,
  calibrationId: string,
): OperationRequest {
  if (mode === 'reuse')
    return { dataset_id, mode, calibration_id: calibrationId };
  return mode === 'manual'
    ? { dataset_id, mode, width, height, workers: workerCount }
    : { dataset_id, mode, width, height };
}

/**
 * Decide whether the current mode or workspace ownership blocks dispatch.
 *
 * @param mode - Selected benchmark or operational execution mode.
 * @param uncertain - Whether the submission outcome still requires reconciliation.
 * @param calibrationId - Identifier of the source calibration for the Reuse request.
 */
function blockedSubmission(
  mode: ExecutionMode,
  uncertain: boolean | undefined,
  calibrationId: string,
) {
  return (
    mode !== 'benchmark' &&
    (uncertain || (mode === 'reuse' && !isRunId(calibrationId)))
  );
}

/** Job form inputs, admission state, and workload action handlers. */
interface Props {
  readonly importAction?: ReactNode;
  readonly controls?: ModeControls;
  readonly datasets: Dataset[];
  readonly disabled: boolean;
  readonly pending: RunRequest | undefined;
  readonly submit: (request: RunRequest) => Promise<void>;
  readonly datasetId: string;
  readonly selectDataset: (id: string) => void;
  readonly compact?: boolean;
  readonly selectedWorker?: number;
  readonly inspectionCounts?: readonly number[];
  readonly selectWorker?: (count: number) => void;
  readonly datasetError?: string;
  readonly retryDatasets?: () => void;
}
/**
 * Render benchmark and operational controls and dispatch the chosen submission.
 *
 * @param props - Inputs for this view or operation.
 * @param props.datasets - Currently available registered datasets.
 * @param props.disabled - Whether the caller has blocked this interaction.
 * @param props.pending - Submission awaiting confirmation or the next recovery action.
 * @param props.submit - Callback that sends the validated request through the owning feature.
 * @param props.datasetId - Identifier of the registered dataset.
 * @param props.selectDataset - Callback that changes the selected registered dataset.
 * @param props.compact - Whether to use the compact control or result treatment.
 * @param props.selectedWorker - Worker configuration currently selected for inspection.
 * @param props.inspectionCounts - Available worker counts supported by the retained evidence.
 * @param props.selectWorker - Action that changes the worker configuration being inspected.
 * @param props.datasetError - Safe message from the current dataset catalog request.
 * @param props.retryDatasets - Action that reloads the current registered dataset catalog.
 * @param props.importAction - UI action that opens the dataset import workflow.
 * @param props.controls - Workload form state and its mode-specific actions.
 * @returns The rendered view for the current inputs.
 */
export default function JobForm({
  datasets,
  disabled,
  pending,
  submit,
  datasetId,
  selectDataset,
  compact = false,
  selectedWorker = 4,
  inspectionCounts = workers,
  selectWorker,
  datasetError = '',
  retryDatasets,
  importAction,
  controls,
}: Props) {
  const id = useId();
  const mode = controls?.value ?? 'benchmark';
  const benchmark = mode === 'benchmark';
  const operation = controls?.execution;
  const calibrationId = controls?.calibrationId.trim().toLowerCase() ?? '';
  const blocked = blockedSubmission(mode, operation?.uncertain, calibrationId);
  const fieldsDisabled = disabled || Boolean(pending);
  const [workerCount, setWorkerCount] = useState<WorkerCount>(1);
  const [customCounts, setCustomCounts] = useState('');
  const [width, setWidth] = useState(String(defaults.width));
  const [height, setHeight] = useState(String(defaults.height));
  const [repetitions, setRepetitions] = useState(String(defaults.repetitions));
  const [tiny, setTiny] = useState(defaults.tiny);
  const [includeSequential, setIncludeSequential] = useState(false);
  const showSequential = pending
    ? pending.include_sequential === true
    : includeSequential;
  const [error, setError] = useState('');
  const [settingsOpen, setSettingsOpen] = useState(!compact);
  const selected = pending?.dataset_id ?? datasetId;
  const shownCounts = pending
    ? (pending.worker_counts?.join(', ') ?? '')
    : customCounts;
  /**
   * Prevent browser form navigation and submit only an admissible request.
   *
   * @param event - Lifecycle observation or browser event being handled.
   */
  function handleSubmit(event: SubmitEvent<HTMLFormElement>) {
    event.preventDefault();
    if (disabled || blocked) return;
    let request: RunRequest = pending ?? {
      ...defaults,
      dataset_id: selected,
      width: Number(width),
      height: Number(height),
      repetitions: Number(repetitions),
      tiny,
      ...(benchmark && includeSequential && { include_sequential: true }),
    };
    if (benchmark && !compact && !pending && customCounts.trim()) {
      try {
        const values = customCounts
          .split(',')
          .map((value) => (/^\d+$/u.test(value.trim()) ? Number(value) : NaN));
        request = { ...request, worker_counts: parseWorkerCounts(values) };
      } catch {
        setError(
          `Enter up to ${maxCustomConfigurations} distinct worker counts from 1 to ${maxCustomWorkerCount}, separated by commas.`,
        );
        setSettingsOpen(true);
        return;
      }
    }
    const dataset = datasets.find(
      (item) => item.dataset_id === request.dataset_id,
    );
    if (!pending && !configurationIsValid(request, mode, dataset)) {
      setError(
        benchmark
          ? `Choose an available dataset, dimensions from ${dimensions.minimum} to ${dimensions.maximum}, and ${repetitionsRange.minimum}–${repetitionsRange.maximum} measured repetitions (${repetitionsRange.tinyMinimum}–${repetitionsRange.maximum} for a tiny functional test).`
          : 'Choose an available dataset and dimensions from 1 to 4096 pixels.',
      );
      setSettingsOpen(true);
      return;
    }
    setError('');
    if (mode !== 'benchmark' && operation) {
      void operation.start(
        operationBody(mode, request, workerCount, calibrationId),
      );
      return;
    }
    submit(request).catch(() =>
      setError('Unable to submit. Retry with the same configuration.'),
    );
  }
  return (
    <section
      className={`card quick-card${compact ? ' compact' : ''}`}
      id="experiment-configuration"
      tabIndex={-1}
      aria-labelledby={`${id}-title`}
    >
      <div className="panel-heading">
        <div>
          <h2 id={`${id}-title`}>
            {compact ? 'Quick experiment' : 'Experiment Configuration'}
          </h2>
          <p>
            {benchmark
              ? 'Configure a measured benchmark run'
              : 'Process a registered dataset once'}
          </p>
        </div>
        <svg
          viewBox="0 0 24 24"
          width="20"
          height="20"
          fill="none"
          stroke="currentColor"
          strokeWidth="1.6"
          aria-hidden="true"
        >
          <path d="M8 3h8m-6 0v7L5 19a2 2 0 0 0 2 3h10a2 2 0 0 0 2-3l-5-9V3M8 16h8" />
        </svg>
      </div>
      <form onSubmit={handleSubmit} noValidate>
        <fieldset disabled={fieldsDisabled}>
          {controls && (
            <ModeField
              id={`${id}-mode`}
              mode={mode}
              disabled={fieldsDisabled}
              select={(value) => {
                setError('');
                controls.select(value);
              }}
            />
          )}
          <div className="form-field">
            <label htmlFor={`${id}-operation`}>Processing operation</label>
            <Select
              id={`${id}-operation`}
              label="Processing operation"
              value={defaults.operation}
              onChange={() => undefined}
              disabled={disabled || Boolean(pending)}
              options={[
                { value: defaults.operation, label: 'Resize + Grayscale' },
              ]}
            />
          </div>
          <div className={compact ? 'form-columns' : 'form-field'}>
            <div className="form-field">
              <label htmlFor={`${id}-dataset`}>Dataset</label>
              {importAction}
              <DatasetSelect
                id={`${id}-dataset`}
                datasets={datasets}
                value={selected}
                onChange={selectDataset}
                disabled={disabled || Boolean(pending)}
              />
            </div>
            {compact && selectWorker && (
              <WorkerSelector
                value={selectedWorker}
                counts={inspectionCounts}
                onChange={selectWorker}
              />
            )}
          </div>
          {mode === 'manual' && (
            <ManualWorkers
              id={`${id}-workers`}
              count={workerCount}
              disabled={fieldsDisabled}
              select={setWorkerCount}
            />
          )}
          {mode === 'reuse' && controls && (
            <div className="form-field">
              <label htmlFor={`${id}-calibration`}>Calibration run ID</label>
              <input
                type="text"
                id={`${id}-calibration`}
                value={controls.calibrationId}
                onChange={(event) =>
                  controls.setCalibrationId(event.target.value)
                }
                aria-describedby={`${id}-reuse-note`}
                maxLength={36}
                spellCheck={false}
                autoComplete="off"
              />
              <p id={`${id}-reuse-note`} className="fine-print">
                Use the same dataset. A completed adaptive run supplies the
                measured worker count and output dimensions.
              </p>
            </div>
          )}
          <details
            hidden={mode === 'reuse'}
            className="benchmark-settings"
            open={settingsOpen}
            onToggle={(event) => setSettingsOpen(event.currentTarget.open)}
          >
            <summary className="disclosure-summary">
              {benchmark ? 'Benchmark settings' : 'Output settings'}{' '}
              <span className="mono">
                {pending?.width ?? width} × {pending?.height ?? height}
                {benchmark && ` · ${pending?.repetitions ?? repetitions} runs`}
                {benchmark && (pending?.tiny ?? tiny) && ' · tiny test'}
              </span>
            </summary>
            <div className="settings-content">
              <div className="form-columns">
                <label>
                  <span>Width (px)</span>
                  <input
                    type="number"
                    min={dimensions.minimum}
                    max={dimensions.maximum}
                    required
                    value={pending?.width ?? width}
                    onChange={(event) => setWidth(event.target.value)}
                  />
                </label>
                <label>
                  <span>Height (px)</span>
                  <input
                    type="number"
                    min={dimensions.minimum}
                    max={dimensions.maximum}
                    required
                    value={pending?.height ?? height}
                    onChange={(event) => setHeight(event.target.value)}
                  />
                </label>
              </div>
              {benchmark && (
                <>
                  {!compact && (
                    <label>
                      <span>Custom worker counts</span>
                      <input
                        type="text"
                        value={shownCounts}
                        aria-describedby={`${id}-custom-counts`}
                        maxLength={60}
                        placeholder="1, 2, 4, 8"
                        onChange={(event) =>
                          setCustomCounts(event.target.value)
                        }
                      />
                      <small id={`${id}-custom-counts`} className="fine-print">
                        Leave blank for 1, 2, 4 and 8. Enter up to{' '}
                        {maxCustomConfigurations} distinct counts from 1 to{' '}
                        {maxCustomWorkerCount}, separated by commas. Host limits
                        apply.
                      </small>
                    </label>
                  )}
                  <label>
                    <span>Measured repetitions per worker</span>
                    <input
                      type="number"
                      min={
                        tiny
                          ? repetitionsRange.tinyMinimum
                          : repetitionsRange.minimum
                      }
                      max={repetitionsRange.maximum}
                      required
                      value={pending?.repetitions ?? repetitions}
                      onChange={(event) => setRepetitions(event.target.value)}
                    />
                  </label>
                  <label className="checkbox-label">
                    <input
                      type="checkbox"
                      checked={showSequential}
                      onChange={(event) =>
                        setIncludeSequential(event.target.checked)
                      }
                    />
                    <span>
                      Compare with sequential execution and verify outputs
                    </span>
                  </label>
                  <label className="checkbox-label">
                    <input
                      type="checkbox"
                      checked={pending?.tiny ?? tiny}
                      onChange={(event) => setTiny(event.target.checked)}
                    />
                    <span>Tiny functional test (not performance evidence)</span>
                  </label>
                </>
              )}
            </div>
          </details>
        </fieldset>
        {datasetError && (
          <p className="request-error">
            {datasetError}{' '}
            <button type="button" onClick={retryDatasets}>
              Retry datasets
            </button>
          </p>
        )}
        {benchmark && (
          <p className={compact ? 'matrix-label sr-only' : 'matrix-label'}>
            Execution matrix{' '}
            <span className="mono">
              {showSequential && 'Sequential + '}
              {pending || compact
                ? (pending?.worker_counts ?? workers).join(' · ')
                : shownCounts.trim() || workers.join(' · ')}{' '}
              workers
            </span>
          </p>
        )}
        {mode === 'adaptive' && (
          <p className="fine-print">
            Experimental adaptive mode spends time calibrating before
            processing. It may fall back to a safe worker count. Faster
            execution is not guaranteed.
          </p>
        )}
        {error && (
          <p role="alert" className="error">
            {error}
          </p>
        )}
        <button
          type="submit"
          className="primary run-button"
          disabled={disabled || blocked || (!selected && !pending)}
        >
          {submitLabel(mode, pending)}
        </button>
        {benchmark && (
          <p className="fine-print">
            {compact && !pending?.worker_counts && !showSequential
              ? `Measured locally · full ${workers.join('/')}-worker matrix.`
              : `One local warm-up, then measured repetitions per configuration. Resize + grayscale uses Lanczos. Seed ${pending?.seed ?? defaults.seed} · sample interval ${pending?.sampling_interval ?? defaults.sampling_interval} s.`}
          </p>
        )}
      </form>
    </section>
  );
}
