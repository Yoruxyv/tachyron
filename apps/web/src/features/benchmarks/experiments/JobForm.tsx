import { useId, useState, type ReactNode, type SubmitEvent } from 'react';

import {
  defaultOperation,
  maxCustomConfigurations,
  maxCustomWorkerCount,
  operationLabels,
  workers,
  type Dataset,
  type ProcessingOperation,
  type RunRequest,
  type WorkerCount,
} from '@/api/contracts';
import { parseProcessingOperation, parseWorkerCounts } from '@/api/decode';
import {
  isRunId,
  type OperationMode,
  type OperationRequest,
} from '@/api/operations';
import Select from '@/components/Select';
import {
  ManualWorkers,
  ModeField,
  type ExecutionMode,
} from '@/features/operations/OperationControls';
import type { useOperationalExecution } from '@/features/operations/useOperationalExecution';

import DatasetSelect from '@/features/datasets/components/DatasetSelect';
import WorkerSelector from '../results/WorkerSelector';

const processingOperations = Object.entries(operationLabels).map(
  ([value, label]) => ({ value, label }),
);

const operationDescriptions: Record<ProcessingOperation, string> = {
  'resize-grayscale-v1': 'Resize and convert to grayscale.',
  'resize-rgb-v1': 'Resize and preserve normalized color in RGB.',
  'resize-gaussian-blur-v1':
    'Soften resized RGB with a fixed 2 px radius. Large outputs or more workers require more memory.',
  'resize-edge-detection-v1':
    'Highlight local contrast in resized grayscale. The outer border keeps its grayscale values.',
};

// Browser defaults and hints mirror RunRequest; the server validates every submission.
const defaults: Omit<RunRequest, 'dataset_id'> = {
  operation: defaultOperation,
  width: 256,
  height: 256,
  repetitions: 5,
  seed: 2026,
  sampling_interval: 0.1,
  tiny: false,
};
const dimensions = { minimum: 1, maximum: 4096 };
const repetitionsRange = { minimum: 5, tinyMinimum: 1, maximum: 20 };
const workerPresets = [
  { id: 'default', label: '1 / 2 / 4 / 8', counts: workers },
  { id: 'pair', label: '1 / 2', counts: [1, 2] },
] as const;
type WorkerPlan = (typeof workerPresets)[number]['id'] | 'custom';

/** State and actions needed to select and submit a workload mode. */
interface ModeControls {
  readonly value: ExecutionMode;
  readonly locked: boolean;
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
  if (mode === 'full-calibration') return 'Start full-workload calibration';
  if (mode === 'reuse') return 'Start with reused calibration';
  return pending ? 'Retry same submission' : '▷ Run experiment';
}

/**
 * Resolve worker counts for both the estimate and submission.
 * @param plan - Selected preset or custom plan.
 * @param draft - Comma-separated custom counts.
 * @returns The valid schedule, or null when the custom counts need correction.
 */
function benchmarkCounts(plan: WorkerPlan, draft: string) {
  const preset = workerPresets.find((option) => option.id === plan);
  if (preset) return preset.counts;
  try {
    return parseWorkerCounts(
      draft
        .split(',')
        .map((value) => (/^\d+$/u.test(value.trim()) ? Number(value) : NaN)),
    );
  } catch {
    return null;
  }
}

/** Recover a pinned plan without converting explicit counts into the default comparison. */
function recoveredWorkerPlan(request: RunRequest): WorkerPlan {
  if (!request.worker_counts) return 'default';
  const paired = workerPresets[1];
  return request.worker_counts.join(',') === paired.counts.join(',')
    ? paired.id
    : 'custom';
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
  if (mode === 'full-calibration' && dataset.input_count > 40) return false;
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
 * @param props.operation - Selected pipeline for a Manual run.
 * @param workerCount - Process worker count selected for the current configuration.
 * @param calibrationId - Identifier of the source calibration for the Reuse request.
 */
function operationBody(
  mode: OperationMode,
  { dataset_id, width, height, operation }: RunRequest,
  workerCount: WorkerCount,
  calibrationId: string,
): OperationRequest {
  if (mode === 'reuse')
    return { dataset_id, mode, calibration_id: calibrationId };
  return mode === 'manual'
    ? { dataset_id, mode, width, height, operation, workers: workerCount }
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

/** Show the proposed run using configuration and catalog values only. */
function ExperimentSummary({
  mode,
  request,
  imageCount,
  fixedWorkers,
  counts,
}: {
  readonly mode: ExecutionMode;
  readonly request: RunRequest;
  readonly imageCount: number | null | undefined;
  readonly fixedWorkers: WorkerCount;
  readonly counts: readonly number[] | null;
}) {
  let size = 'Check dimensions';
  if (mode === 'reuse') size = 'From calibration';
  else if (validDimension(request.width) && validDimension(request.height)) {
    size = `${request.width} × ${request.height} px`;
  }
  const benchmark = mode === 'benchmark';
  const configurationCount =
    counts && counts.length + Number(request.include_sequential === true);
  let configurations = 'Chosen during calibration';
  if (mode === 'full-calibration') configurations = '1W · 4W';
  if (mode === 'reuse') configurations = 'From calibration';
  if (mode === 'manual') configurations = `${fixedWorkers}W`;
  if (benchmark) {
    configurations = counts
      ? [
          ...(request.include_sequential ? ['Sequential'] : []),
          ...counts.map((count) => `${count}W`),
        ].join(' · ')
      : 'Check worker counts';
  }

  return (
    <dl className="experiment-summary" data-benchmark={benchmark}>
      <div>
        <dt>Images</dt>
        <dd>{imageCount?.toLocaleString() ?? '—'}</dd>
      </div>
      <div>
        <dt>Output</dt>
        <dd>{size}</dd>
      </div>
      <div className="summary-configurations">
        <dt>Configurations</dt>
        <dd>{configurations}</dd>
      </div>
      {benchmark && (
        <>
          <div>
            <dt>Measured batches</dt>
            <dd>
              {configurationCount !== null && validRepetitions(request)
                ? configurationCount * request.repetitions
                : '—'}
            </dd>
          </div>
          <div>
            <dt>Warm-up batches</dt>
            <dd>{configurationCount ?? '—'}</dd>
          </div>
        </>
      )}
    </dl>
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
  const [processingOperation, setProcessingOperation] = useState<
    RunRequest['operation']
  >(defaults.operation);
  const [workerPlan, setWorkerPlan] = useState<WorkerPlan>('default');
  const [customCounts, setCustomCounts] = useState('');
  const [width, setWidth] = useState(String(defaults.width));
  const [height, setHeight] = useState(String(defaults.height));
  const [repetitions, setRepetitions] = useState(String(defaults.repetitions));
  const [tiny, setTiny] = useState(defaults.tiny);
  const [includeSequential, setIncludeSequential] = useState(false);
  const [error, setError] = useState('');
  const [settingsOpen, setSettingsOpen] = useState(false);
  const selected = pending?.dataset_id ?? datasetId;
  const dataset = datasets.find((item) => item.dataset_id === selected);
  const plan = pending ? recoveredWorkerPlan(pending) : workerPlan;
  const counts = pending?.worker_counts ?? benchmarkCounts(plan, customCounts);
  const request: RunRequest = pending ?? {
    ...defaults,
    dataset_id: selected,
    operation:
      mode === 'adaptive' || mode === 'full-calibration'
        ? defaultOperation
        : processingOperation,
    width: Number(width),
    height: Number(height),
    repetitions: Number(repetitions),
    tiny,
    ...(benchmark && includeSequential && { include_sequential: true }),
  };
  /**
   * Prevent browser form navigation and submit only an admissible request.
   *
   * @param event - Lifecycle observation or browser event being handled.
   */
  function handleSubmit(event: SubmitEvent<HTMLFormElement>) {
    event.preventDefault();
    if (disabled || blocked) return;
    if (benchmark && counts === null) {
      setError(
        `Enter up to ${maxCustomConfigurations} distinct worker counts from 1 to ${maxCustomWorkerCount}, separated by commas.`,
      );
      return;
    }
    if (!pending && !configurationIsValid(request, mode, dataset)) {
      setError(
        benchmark
          ? `Choose an available dataset, dimensions from ${dimensions.minimum} to ${dimensions.maximum}, and ${repetitionsRange.minimum}–${repetitionsRange.maximum} measured repetitions (${repetitionsRange.tinyMinimum}–${repetitionsRange.maximum} with Quick test).`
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
    const submission =
      !pending && plan !== 'default' && counts
        ? { ...request, worker_counts: [...counts] }
        : request;
    submit(submission).catch(() =>
      setError('Unable to submit. Retry with the same configuration.'),
    );
  }
  const outputSize = (
    <fieldset
      className="output-size"
      aria-labelledby={compact ? undefined : `${id}-output-dimensions`}
    >
      {compact && <legend>Output dimensions</legend>}
      <div className="form-columns">
        <label className="form-field">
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
        <label className="form-field">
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
    </fieldset>
  );
  const operationField = (
    <div className="form-field">
      <label htmlFor={`${id}-operation`}>Operation</label>
      <Select
        id={`${id}-operation`}
        label="Processing operation"
        descriptionId={`${id}-operation-note`}
        value={request.operation}
        options={processingOperations}
        disabled={
          fieldsDisabled || mode === 'adaptive' || mode === 'full-calibration'
        }
        onChange={(value) =>
          setProcessingOperation(parseProcessingOperation(value))
        }
      />
      <p id={`${id}-operation-note`} className="fine-print">
        {operationDescriptions[request.operation]}
      </p>
    </div>
  );
  const repetitionsField = (
    <label>
      <span>Measured repetitions per configuration</span>
      <input
        type="number"
        min={
          request.tiny ? repetitionsRange.tinyMinimum : repetitionsRange.minimum
        }
        max={repetitionsRange.maximum}
        required
        value={pending?.repetitions ?? repetitions}
        onChange={(event) => setRepetitions(event.target.value)}
      />
    </label>
  );
  const benchmarkChoices = (
    <div className="benchmark-choices">
      <div className="benchmark-choice">
        <label className="checkbox-label">
          <input
            type="checkbox"
            checked={request.include_sequential === true}
            aria-describedby={`${id}-sequential`}
            onChange={(event) => setIncludeSequential(event.target.checked)}
          />
          <span>Compare with sequential execution</span>
        </label>
        <p id={`${id}-sequential`} className="fine-print">
          Verify decoded outputs against direct execution in the controller. A
          one-worker pool starts a separate process.
        </p>
      </div>
      <div className="benchmark-choice">
        <label className="checkbox-label">
          <input
            type="checkbox"
            checked={request.tiny}
            aria-describedby={`${id}-quick-test`}
            onChange={(event) => setTiny(event.target.checked)}
          />
          <span>Quick test</span>
        </label>
        <p id={`${id}-quick-test`} className="fine-print">
          Allows fewer repetitions for a functional check. Timings are
          unsuitable for performance comparisons.
        </p>
      </div>
    </div>
  );
  const datasetField = (
    <div className="form-field">
      <label htmlFor={`${id}-dataset`}>Dataset</label>
      <DatasetSelect
        id={`${id}-dataset`}
        datasets={datasets}
        value={selected}
        onChange={selectDataset}
        disabled={fieldsDisabled}
      />
      {importAction}
    </div>
  );
  const processing =
    mode === 'reuse' && controls ? (
      <div className="form-field">
        <label htmlFor={`${id}-calibration`}>Calibration run ID</label>
        <input
          type="text"
          id={`${id}-calibration`}
          value={controls.calibrationId}
          onChange={(event) => controls.setCalibrationId(event.target.value)}
          aria-describedby={`${id}-reuse-note`}
          maxLength={36}
          spellCheck={false}
          autoComplete="off"
        />
        <p id={`${id}-reuse-note`} className="fine-print">
          Use the same dataset. A completed calibration supplies the worker
          count and output dimensions.
        </p>
      </div>
    ) : (
      <div className="processing-fields">
        {outputSize}
        {operationField}
        {mode === 'manual' && (
          <ManualWorkers
            id={`${id}-workers`}
            count={workerCount}
            disabled={fieldsDisabled}
            select={setWorkerCount}
          />
        )}
      </div>
    );
  return (
    <section
      className={`card quick-card${compact ? ' compact' : ''}`}
      id={compact ? undefined : 'experiment-configuration'}
      tabIndex={-1}
      aria-labelledby={`${id}-title`}
    >
      <div className="panel-heading">
        <h2 id={`${id}-title`}>
          {compact ? 'Quick experiment' : 'Experiment Configuration'}
        </h2>
      </div>
      <form onSubmit={handleSubmit} noValidate>
        {compact ? (
          <fieldset className="quick-fields" disabled={fieldsDisabled}>
            <div className="form-columns">
              {datasetField}
              {selectWorker && (
                <WorkerSelector
                  value={selectedWorker}
                  counts={inspectionCounts}
                  onChange={selectWorker}
                />
              )}
            </div>
            <details
              className="benchmark-settings"
              open={settingsOpen}
              onToggle={(event) => setSettingsOpen(event.currentTarget.open)}
            >
              <summary className="disclosure-summary">
                Benchmark settings{' '}
                <span className="mono">
                  {operationLabels[request.operation]} ·{' '}
                  {pending?.width ?? width} × {pending?.height ?? height}
                  {` · ${pending?.repetitions ?? repetitions} runs`}
                  {request.tiny && ' · Quick test'}
                </span>
              </summary>
              <div className="settings-content">
                {operationField}
                {outputSize}
                {repetitionsField}
                {benchmarkChoices}
              </div>
            </details>
          </fieldset>
        ) : (
          <div className="configuration-groups">
            <section aria-labelledby={`${id}-workload`}>
              <h3 id={`${id}-workload`}>Workload</h3>
              <div className="workload-fields">
                {controls && (
                  <ModeField
                    id={`${id}-mode`}
                    mode={mode}
                    disabled={controls.locked}
                    select={(value) => {
                      setError('');
                      controls.select(value);
                    }}
                  />
                )}
                <fieldset data-tour-target="dataset" disabled={fieldsDisabled}>
                  {datasetField}
                </fieldset>
              </div>
            </section>
            <section
              data-tour-target="processing"
              aria-labelledby={`${id}-processing`}
            >
              <header className="configuration-heading">
                <h3 id={`${id}-processing`}>Processing</h3>
                {mode !== 'reuse' && (
                  <p id={`${id}-output-dimensions`}>Output dimensions</p>
                )}
              </header>
              <fieldset disabled={fieldsDisabled}>{processing}</fieldset>
            </section>
            {benchmark && (
              <section
                className="benchmark-configuration"
                aria-labelledby={`${id}-options`}
              >
                <h3 id={`${id}-options`}>Benchmark options</h3>
                <fieldset
                  className="benchmark-options"
                  disabled={fieldsDisabled}
                >
                  <fieldset className="worker-plan" data-tour-target="workers">
                    <legend>Worker counts</legend>
                    <div className="worker-presets">
                      {[
                        ...workerPresets,
                        { id: 'custom', label: 'Custom' } as const,
                      ].map((option) => (
                        <label key={option.id}>
                          <input
                            type="radio"
                            name={`${id}-worker-plan`}
                            checked={plan === option.id}
                            onChange={() => {
                              setWorkerPlan(option.id);
                              setError('');
                            }}
                          />
                          <span>{option.label}</span>
                        </label>
                      ))}
                    </div>
                    {plan === 'custom' && (
                      <div className="form-field custom-worker-field">
                        <label htmlFor={`${id}-custom-counts`}>
                          Custom worker counts
                        </label>
                        <input
                          id={`${id}-custom-counts`}
                          type="text"
                          value={
                            pending?.worker_counts?.join(', ') ?? customCounts
                          }
                          aria-describedby={`${id}-count-limits`}
                          maxLength={60}
                          placeholder="e.g. 1, 3, 6"
                          onChange={(event) => {
                            setCustomCounts(event.target.value);
                            setError('');
                          }}
                        />
                        <p id={`${id}-count-limits`} className="fine-print">
                          Enter up to {maxCustomConfigurations} distinct counts
                          from 1 to {maxCustomWorkerCount}, separated by commas.
                          Host limits apply.
                        </p>
                      </div>
                    )}
                  </fieldset>
                  {repetitionsField}
                  {benchmarkChoices}
                </fieldset>
              </section>
            )}
          </div>
        )}
        {datasetError && (
          <p className="request-error">
            {datasetError}{' '}
            <button type="button" onClick={retryDatasets}>
              Retry datasets
            </button>
          </p>
        )}
        {error && (
          <p role="alert" className="error">
            {error}
          </p>
        )}
        {compact ? (
          <p className="sr-only">
            Configurations{' '}
            <span>
              {request.include_sequential && 'Sequential + '}
              {(counts ?? workers).join(' · ')} workers
            </span>
          </p>
        ) : (
          <section
            className="experiment-plan"
            aria-labelledby={`${id}-run-plan`}
            data-tour-target="plan"
          >
            <h3 id={`${id}-run-plan`}>Run plan</h3>
            <ExperimentSummary
              mode={mode}
              request={request}
              imageCount={dataset?.input_count}
              fixedWorkers={workerCount}
              counts={counts}
            />
            <p className="fine-print">
              More workers can use more CPU and memory, slow your system, and
              yield little or no speedup.
            </p>
          </section>
        )}
        <div className="form-action">
          {benchmark && !compact && (
            <details className="experiment-method">
              <summary className="disclosure-summary">
                Benchmark methodology
              </summary>
              <p className="fine-print">
                One warm-up per configuration. Lanczos resize · seed{' '}
                {request.seed} · resource sampling every{' '}
                {request.sampling_interval} s.
              </p>
            </details>
          )}
          {mode === 'adaptive' && (
            <p className="fine-print">
              Calibration adds work before processing and may fall back to a
              safe worker count.
            </p>
          )}
          {mode === 'full-calibration' && (
            <p className="fine-print">
              For recurring datasets of up to 40 images. Compares one and four
              workers in up to 12 complete executions over a two-minute trial
              admission window, then runs once to produce final outputs.
            </p>
          )}
          <button
            type="submit"
            className="primary run-button"
            disabled={disabled || blocked || (!selected && !pending)}
          >
            {submitLabel(mode, pending)}
          </button>
        </div>
      </form>
    </section>
  );
}
