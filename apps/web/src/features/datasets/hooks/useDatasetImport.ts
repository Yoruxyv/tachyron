import { useCallback, useEffect, useMemo, useRef, useState } from 'react';

import type { Dataset } from '@/api/contracts';
import { ApiError } from '@/api/benchmarks';
import {
  cancelImport,
  getImport,
  getImportPolicy,
  importMessage,
  importTerminal,
  uploadImport,
  type ImportOperation,
  type ImportPolicy,
} from '@/api/datasetImports';
import {
  PreparationError,
  preparationFailed,
  prepareImport,
  type Preparation,
} from '../prepareImport';
import { reviewFile, type ReviewFile } from '../reviewFile';

export type { ReviewFile } from '../reviewFile';
/** State used by the review dialog to explain import progress and recovery. */
export interface ImportFeedback {
  readonly id: number;
  readonly kind: 'failure' | 'recovery';
  readonly title: string;
  readonly message: string;
  readonly announce?: boolean;
}
const key = 'tachyron.import.v1';
const preAdmissionErrors = new Set([
  'import_busy',
  'workload_busy',
  'catalog_capacity',
  'dataset_id_conflict',
  'coordinator_unavailable',
  'request_forbidden',
  'invalid_host',
  'invalid_request',
  'invalid_multipart',
]);

/** Owner of one preparation and upload attempt and its cancellation signal. */
interface ImportAttempt {
  readonly id: string;
  readonly controller: AbortController;
  phase: 'preparing' | 'uploading';
}

/**
 * Review the chosen files and retain only inputs allowed by current policy.
 *
 * @param files - Files included in the reviewed folder selection.
 * @param policy - Server-provided limits used to review an import.
 */
function reviewSelection(files: ReviewFile[], policy: ImportPolicy | null) {
  const included = files.filter((entry) => entry.included);
  const bytes = included.reduce((total, entry) => total + entry.file.size, 0);
  return {
    included,
    bytes,
    unsupported: files.filter((entry) => entry.unsupported),
    problems: included.filter((entry) => entry.problem),
    overLimit:
      !policy ||
      included.length > policy.max_files ||
      bytes > policy.max_total_bytes,
  };
}

/** Recover the current tab's import ID only when it has the expected format. */
function restore(): string {
  try {
    const value = sessionStorage.getItem(key) ?? '';
    return /^[\da-f]{8}(?:-[\da-f]{4}){3}-[\da-f]{12}$/u.test(value)
      ? value
      : '';
  } catch {
    return '';
  }
}
/**
 * Own one import attempt through preparation, upload, and receipt recovery.
 * @param onReady - Callback invoked when the API confirms a registered dataset.
 * @returns Folder review, progress and recovery state, and choose, start, and cancel actions.
 */
export function useDatasetImport(onReady: (dataset: Dataset) => void) {
  const [files, setFiles] = useState<ReviewFile[]>([]);
  const [open, setOpen] = useState(false);
  const [feedback, setFeedback] = useState<ImportFeedback | null>(null);
  const feedbackId = useRef(0);
  const initiated = useRef(false);
  const [reviewing, setReviewing] = useState(false);
  const [selectionRevision, setSelectionRevision] = useState(0);
  const [name, setName] = useState('');
  const [policy, setPolicy] = useState<ImportPolicy | null>(null);
  const [operation, setOperation] = useState<ImportOperation | null>(null);
  const [identifier, setIdentifier] = useState(restore);
  const [polling, setPolling] = useState(Boolean(identifier));
  const [phase, setPhase] = useState<ImportAttempt['phase'] | null>(null);
  const [prepared, setPrepared] = useState(0);
  const [progress, setProgress] = useState<number | null>(null);
  const [error, setError] = useState('');
  const [cancelling, setCancelling] = useState(false);
  const [revision, setRevision] = useState(0);
  const attempt = useRef<ImportAttempt | null>(null);
  const generation = useRef(0);
  const delivered = useRef('');
  const observed = useRef<ImportOperation | null>(null);
  const ready = useRef(onReady);
  const selection = useMemo(
    () => reviewSelection(files, policy),
    [files, policy],
  );
  const hasUnfinishedOperation = Boolean(
    identifier && (!operation || !importTerminal(operation)),
  );
  const busy = reviewing || phase !== null || hasUnfinishedOperation;
  useEffect(() => {
    ready.current = onReady;
  }, [onReady]);
  useEffect(() => {
    if (error && open)
      setFeedback({
        id: ++feedbackId.current,
        kind: 'failure',
        title: 'Dataset import needs attention',
        message: error,
      });
  }, [error, open]);
  const accept = useCallback((value: ImportOperation) => {
    const previous = observed.current;
    if (
      previous?.operation_id === value.operation_id &&
      (importTerminal(previous) ||
        (previous.state === 'VALIDATING' && value.state === 'RECEIVING') ||
        (previous.cancel_requested &&
          !value.cancel_requested &&
          !importTerminal(value)))
    )
      return;
    observed.current = value;
    setOperation(value);
    if (value.state !== 'READY') setOpen(true);
    if (importTerminal(value)) {
      setPolling(false);
      if (
        value.state === 'READY' &&
        value.dataset &&
        delivered.current !== value.operation_id
      ) {
        delivered.current = value.operation_id;
        ready.current(value.dataset);
        setError('');
        setFiles([]);
        setOpen(false);
        if (initiated.current)
          setFeedback({
            id: ++feedbackId.current,
            kind: 'recovery',
            title: 'Dataset registered',
            message: 'The imported dataset is available for selection.',
          });
      } else if (value.error_code) setError(importMessage(value.error_code));
    }
  }, []);
  useEffect(() => {
    const controller = new AbortController();
    getImportPolicy(controller.signal)
      .then(setPolicy)
      .catch(() => {
        if (!controller.signal.aborted)
          setError(
            'Import policy unavailable. Retry when the local API is available.',
          );
      });
    return () => controller.abort();
  }, [revision]);
  useEffect(() => {
    if (!identifier || !polling) return;
    const controller = new AbortController();
    let timer: ReturnType<typeof setTimeout> | undefined;
    let failures = 0;
    /** Poll the owned import receipt while the effect remains current. */
    async function poll() {
      try {
        const value = await getImport(identifier, controller.signal);
        if (controller.signal.aborted) return;
        accept(value);
        failures = 0;
        if (importTerminal(value)) return;
      } catch {
        if (controller.signal.aborted) return;
        failures += 1;
        if (failures >= 5) {
          setPolling(false);
          setOpen(true);
          setError(
            'Operation outcome unconfirmed. Check status before starting another import.',
          );
          return;
        }
      }
      timer = setTimeout(() => {
        void poll();
      }, 1000);
    }
    void poll();
    return () => {
      controller.abort();
      clearTimeout(timer);
    };
  }, [identifier, polling, revision, accept]);
  useEffect(
    () => () => {
      generation.current += 1;
      attempt.current?.controller.abort();
      attempt.current = null;
    },
    [],
  );

  /**
   * Review a new folder and replace the previous local selection.
   *
   * @param selected - Current selection held by the owning feature.
   */
  async function choose(selected: File[]) {
    if (attempt.current || phase !== null || hasUnfinishedOperation) return;
    const current = ++generation.current;
    setSelectionRevision((value) => value + 1);
    setOpen(true);
    setReviewing(true);
    setFiles([]);
    setError('');
    setFeedback(null);
    setIdentifier('');
    setPolling(false);
    setOperation(null);
    observed.current = null;
    setProgress(null);
    setPrepared(0);
    setCancelling(false);
    initiated.current = false;
    try {
      sessionStorage.removeItem(key);
    } catch {
      setError('Reload recovery is unavailable. Keep this tab open.');
    }
    try {
      if (!selected.length) {
        setError(
          'No usable files were selected. Empty folders are not exposed by every browser. Choose another folder.',
        );
        return;
      }
      if (selected.length > 10000) {
        setError('Choose a folder with at most 10,000 entries.');
        return;
      }
      const reviewed: ReviewFile[] = [];
      for (const file of selected) {
        if (current !== generation.current) return;
        reviewed.push(
          await reviewFile(file, policy?.max_file_bytes ?? 33554432),
        );
      }
      if (current !== generation.current) return;
      setName(
        selected[0]?.webkitRelativePath.split('/')[0] || 'Imported images',
      );
      reviewed.sort((a, b) => a.path.localeCompare(b.path));
      setFiles(reviewed);
      if (reviewed.some((entry) => entry.unsupported))
        setError(
          'Unsupported files detected. Remove them and select the folder again. No files were uploaded.',
        );
    } catch {
      if (current === generation.current)
        setError('Unable to read this folder. Select it again.');
    } finally {
      if (current === generation.current) setReviewing(false);
    }
  }

  /** Reserve a local attempt before preparation can interleave with another submission. */
  function start() {
    if (!policy || reviewing || phase || identifier || attempt.current) return;
    const { included, overLimit, unsupported, problems } = selection;
    if (
      !included.length ||
      overLimit ||
      unsupported.length ||
      problems.length
    ) {
      setError('Review included files and import limits before confirming.');
      return;
    }
    const next: ImportAttempt = {
      id: crypto.randomUUID(),
      controller: new AbortController(),
      phase: 'preparing',
    };
    attempt.current = next;
    generation.current += 1;
    initiated.current = true;
    setError('');
    setPhase('preparing');
    setPrepared(0);
    setOperation(null);
    observed.current = null;
    void prepareAndUpload(next, policy, {
      files: included.map((entry) => entry.file),
      paths: included.map((entry) => entry.path),
      displayName: name,
      excluded: files.length - included.length,
    });
  }

  /**
   * Prepare metadata then send the upload under the same attempt owner.
   *
   * @param pending - Submission awaiting confirmation or the next recovery action.
   * @param policy - Server-provided limits used to review an import.
   * @param input - Input supplied by the feature or its test fixture.
   */
  async function prepareAndUpload(
    pending: ImportAttempt,
    policy: ImportPolicy,
    input: Preparation,
  ) {
    const { signal } = pending.controller;
    try {
      const { metadata, digest } = await prepareImport(
        input,
        signal,
        setPrepared,
      );
      if (signal.aborted) return;
      if (new TextEncoder().encode(metadata).length > policy.metadata_bytes) {
        setError('Selection metadata is too large. Choose a smaller folder.');
        return;
      }
      const body = new FormData();
      body.append('metadata', metadata);
      input.files.forEach((file, index) =>
        body.append(`file-${index}`, file, 'image'),
      );
      const timeout =
        (policy.receive_seconds +
          policy.image_seconds * (input.files.length + 1) +
          30) *
        1000;
      await sendPreparedImport(pending, body, digest, timeout);
    } catch (failure) {
      if (!signal.aborted)
        setError(
          failure instanceof PreparationError
            ? failure.message
            : preparationFailed,
        );
    } finally {
      if (attempt.current === pending) {
        attempt.current = null;
        setPhase(null);
      }
    }
  }

  /**
   * Persist the operation ID and send the exact reviewed files and digest.
   *
   * @param pending - Submission awaiting confirmation or the next recovery action.
   * @param body - Validated request payload for this operation.
   * @param digest - SHA-256 digest linking the reviewed import metadata to admission.
   * @param timeout - Maximum duration allowed before signalling a timeout.
   */
  async function sendPreparedImport(
    pending: ImportAttempt,
    body: FormData,
    digest: string,
    timeout: number,
  ) {
    const {
      id,
      controller: { signal },
    } = pending;
    try {
      sessionStorage.setItem(key, id);
    } catch {
      setError('Reload recovery is unavailable. Keep this tab open.');
    }
    pending.phase = 'uploading';
    setIdentifier(id);
    setPolling(true);
    setPhase('uploading');
    try {
      const value = await uploadImport(
        body,
        id,
        digest,
        timeout,
        signal,
        (value) => {
          if (!signal.aborted) setProgress(value);
        },
      );
      if (!signal.aborted) accept(value);
    } catch (failure) {
      await reconcileUploadFailure(failure, id, signal);
    }
  }

  /**
   * Read existing receipt evidence before deciding whether an upload failed.
   *
   * @param failure - Failure received from the current request.
   * @param id - Stable identifier of the selected or retained entity.
   * @param signal - Abort signal owned by the caller or active request.
   */
  async function reconcileUploadFailure(
    failure: unknown,
    id: string,
    signal: AbortSignal,
  ) {
    // A status poll can confirm the outcome while the upload's own lookup is in flight.
    /** Check whether the current attempt has reconciled its outcome. */
    const outcomeKnown = () =>
      observed.current !== null && importTerminal(observed.current);
    if (signal.aborted || outcomeKnown()) return;
    setError('Upload response unconfirmed. Check operation status.');
    if (!(failure instanceof ApiError) || failure.status === 0) return;
    try {
      const value = await getImport(id, signal);
      if (!signal.aborted) accept(value);
    } catch (error) {
      if (
        signal.aborted ||
        outcomeKnown() ||
        !(error instanceof ApiError) ||
        error.status !== 404 ||
        !preAdmissionErrors.has(failure.code)
      )
        return;
      // Release a definitively rejected submission only after checking its receipt.
      setIdentifier('');
      setOperation(null);
      observed.current = null;
      setPolling(false);
      setError(failure.message);
      try {
        sessionStorage.removeItem(key);
      } catch {
        setError('Import rejected. Reload recovery storage is unavailable.');
      }
    }
  }

  /** Stop local preparation or request cancellation of owned server work. */
  async function cancel() {
    if (cancelling) return;
    const pending = attempt.current;
    attempt.current = null;
    pending?.controller.abort();
    setPhase(null);
    if (reviewing || pending?.phase === 'preparing') {
      generation.current += 1;
      setReviewing(false);
      return;
    }
    const id = pending?.id ?? identifier;
    if (!id) return;
    const current = generation.current;
    setCancelling(true);
    try {
      const value = await cancelImport(id, new AbortController().signal);
      if (current !== generation.current) return;
      accept(value);
      if (!observed.current || !importTerminal(observed.current))
        setPolling(true);
    } catch {
      if (current === generation.current)
        setError('Cancellation unconfirmed. Check operation status.');
    } finally {
      if (current === generation.current) setCancelling(false);
    }
  }
  return {
    open,
    feedback,
    cancelling,
    show: () => setOpen(true),
    close: () => {
      if (busy || attempt.current) return;
      setOpen(false);
      setFiles([]);
      setError('');
    },
    requireConfirmation: () =>
      setFeedback({
        id: ++feedbackId.current,
        kind: 'failure',
        title: 'Confirm the workload',
        announce: false,
        message:
          'Acknowledge the included images and exclusions before importing.',
      }),
    files,
    selection,
    reviewing,
    selectionRevision,
    name,
    setName,
    policy,
    operation,
    preparing: phase === 'preparing',
    prepared,
    uploading: phase === 'uploading',
    progress,
    error,
    polling,
    identifier,
    busy,
    choose,
    start,
    cancel,
    toggle: (index: number) =>
      setFiles((items) =>
        items.map((item, i) =>
          i === index ? { ...item, included: !item.included } : item,
        ),
      ),
    check: () => {
      setPolling(Boolean(identifier));
      setRevision((value) => value + 1);
    },
  };
}
