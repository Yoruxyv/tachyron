# Copyright (c) 2026 Hans Valerie
"""One lifespan-owned consumer, a bounded waiting queue, and durable job states."""

import logging
import sqlite3
from collections import deque
from contextlib import suppress
from datetime import UTC, datetime
from pathlib import Path
from threading import Condition, Event, Thread
from uuid import uuid4

import psutil

from tachyron.benchmarking.exports import read_experiment
from tachyron.benchmarking.models import (
    BenchmarkCapacityError,
    BenchmarkError,
    CustomBenchmarkConfig,
    RunRecord,
    scheduled_counts,
)
from tachyron.benchmarking.runner import run_experiment
from tachyron.execution.full_calibration import FULL_MAX_FILES
from tachyron.execution.live import LiveSnapshot, LiveTelemetry, RetainedOperation
from tachyron.imports.models import TERMINAL as IMPORT_TERMINAL
from tachyron.imports.models import DatasetImportError, Operation
from tachyron.imports.service import Session
from tachyron.imports.storage import Catalog
from tachyron.jobs.models import (
    TERMINAL,
    DatasetInfo,
    Job,
    JobState,
    Metrics,
    RunRequest,
)
from tachyron.jobs.operations import (
    RETAINED_OPERATIONS,
    OperationalJob,
    OperationRequest,
)
from tachyron.persistence import HistoryStore
from tachyron.processing import DatasetManifest, ProcessingError, build_manifest
from tachyron.processing.dataset import dataset_root
from tachyron.settings import Settings
from tachyron.workers import WorkerExecutionError, defer_startup_interrupt

logger = logging.getLogger(__name__)


def stamp() -> str:
    """Use timezone-aware UTC for durable lifecycle timestamps.

    Returns:
        UTC timestamp formatted as ISO 8601.
    """
    return datetime.now(UTC).isoformat()


class AdmissionError(ValueError):
    """A safe admission/cancellation rejection, separate from core failures."""

    def __init__(self, code: str, status: int) -> None:
        """Initialize an admission refusal with its safe public code and HTTP status.

        Args:
            code: Machine-readable classification exposed by this result.
            status: HTTP response status or code expected by the caller.
        """
        super().__init__(code)
        self.code = code
        self.status = status


def _benchmark_batch_count(request: RunRequest, manifest: DatasetManifest) -> int:
    """Check output and comparison budgets before reserving the queue slot.

    Args:
        request: Incoming request or validated submission handled by this entry
            point.
        manifest: Frozen ordered input entries and their resource limits.

    Raises:
        AdmissionError: The operation cannot proceed under the above contract.
    """
    input_count = len(manifest.entries)
    transform = request.transform()
    manifest.limits.check_output(transform, input_count)
    schedule = request.benchmark_config()
    if isinstance(schedule, CustomBenchmarkConfig):
        try:
            schedule.validate_budget(input_count, transform)
        except BenchmarkError as error:
            raise AdmissionError("comparison_budget_exceeded", 422) from error
    return len(scheduled_counts(schedule)) * (request.repetitions + 1)


def _benchmark_outcome(
    result: Metrics | None, error_code: str | None
) -> tuple[JobState, str | None]:
    """Resolve the durable job state while retaining any execution error.

    Args:
        result: Result received from the execution or validation step.
        error_code: Stable terminal error code, or None when absent.
    """
    if error_code is not None or result is None:
        return "FAILED", error_code
    experiment = result.experiment
    if experiment.status == "success":
        return "COMPLETED", None
    if experiment.status == "interrupted":
        return "CANCELLED", None
    records = experiment.records
    return "FAILED", records[-1].error_code if records else "execution_failure"


class Coordinator:
    """Own one benchmark consumer and only queued/active cancellation signals."""

    def __init__(self, settings: Settings) -> None:
        """Initialize coordination state with storage and workload ownership deferred to
        startup.

        Args:
            settings: Operator settings for directories, datasets, and admission bounds.
        """
        self.settings = settings
        self._condition = Condition()
        self._queue: deque[str] = deque()
        self._signals: dict[str, Event] = {}
        self._operation: OperationalJob | None = None
        self._operational_snapshots: dict[str, LiveTelemetry] = {}
        self._closing = False
        self._healthy = False
        self._thread: Thread | None = None
        self._manifests: dict[str, DatasetManifest] = {}
        self.datasets: list[DatasetInfo] = []
        self.catalog: Catalog
        self.import_session: Session | None = None
        self._import_reserved = False

    def start(self) -> None:
        """Initialize history and discovery before accepting work; clean up on error.

        Raises:
            ValueError: Invalid settings or unsupported history schema.
            OSError: Unsafe or inaccessible storage.
            sqlite3.Error: Another owner or unavailable/corrupt history.
        """
        if self._thread is not None:
            raise RuntimeError("Coordinator already started")
        managed_path = self.settings.dataset_dir or self.settings.data_dir.with_name(
            self.settings.data_dir.name + "-datasets"
        )
        self._check_storage_paths(managed_path)
        self.settings.data_dir.mkdir(parents=True, exist_ok=True)
        self.directory = dataset_root(self.settings.data_dir)
        self.store = HistoryStore(self.directory / "history.sqlite3")
        try:
            self.catalog = Catalog(managed_path, self.settings.import_limits)
            self.catalog.recover()
            self._discover()
            if set(self.settings.datasets) & {
                item.dataset_id for item in self.catalog.datasets()
            }:
                raise ValueError("Environment and managed dataset identifiers collide")
            self.store.recover(stamp())
            self._healthy = True
            self._thread = Thread(target=self._work, name="tachyron-jobs")
            with defer_startup_interrupt():
                self._thread.start()
        except BaseException:
            self._healthy = False
            self.close()
            raise

    def _check_storage_paths(self, managed_path: Path) -> None:
        """Reject overlapping storage namespaces before opening or creating stores.

        Args:
            managed_path: Resolved managed dataset storage path to compare with history
                and registered input roots.

        Raises:
            ValueError: Managed datasets, history and inputs must not overlap. History
                and datasets must not overlap.
        """
        candidate = self.settings.data_dir.resolve()
        managed = managed_path.resolve()
        roots = tuple(root.resolve() for root in self.settings.datasets.values())
        if any(
            managed.is_relative_to(other) or other.is_relative_to(managed)
            for other in (candidate, *roots)
        ):
            raise ValueError("Managed datasets, history and inputs must not overlap")
        if any(
            candidate.is_relative_to(root) or root.is_relative_to(candidate)
            for root in roots
        ):
            raise ValueError("History and datasets must not overlap")

    def _discover(self) -> None:
        """Freeze each allowlisted manifest; preserve unavailable dataset entries."""
        for name, root in sorted(self.settings.datasets.items()):
            try:
                canonical = dataset_root(root)
                manifest = build_manifest(canonical)
            except (OSError, ProcessingError):
                self.datasets.append(
                    DatasetInfo(dataset_id=name, error_code="dataset_unavailable")
                )
                continue
            self._manifests[name] = manifest
            self.datasets.append(
                DatasetInfo(
                    dataset_id=name,
                    manifest_sha256=manifest.sha256,
                    input_count=len(manifest.entries),
                    total_bytes=manifest.total_bytes,
                )
            )

    def submit(self, request: RunRequest, key: str | None = None) -> Job:
        """Persist admission before returning 202; never start an unqueued job.

        Args:
            request: Incoming request or validated submission handled by this entry
                point.
            key: Lookup or idempotency key for the supplied record.

        Returns:
            The accepted, updated, or retained job document.

        Raises:
            AdmissionError: The operation cannot proceed under the above contract.
        """
        with self._condition:
            if not self._healthy or self._closing:
                raise AdmissionError("coordinator_unavailable", 503)
            if key is not None and (previous := self.store.by_key(key)) is not None:
                if previous.request != request:
                    raise AdmissionError("idempotency_conflict", 409)
                return previous
            if self._import_reserved:
                raise AdmissionError("import_in_progress", 409)
            if self._operation is not None:
                raise AdmissionError("workload_busy", 409)
            manifest = self.resolve_manifest(request.dataset_id)
            total_batches = _benchmark_batch_count(request, manifest)
            if len(self._queue) >= self.settings.queue_capacity:
                raise AdmissionError("queue_full", 429)
            job = Job(
                id=str(uuid4()),
                request=request,
                manifest_sha256=manifest.sha256,
                input_count=len(manifest.entries),
                created_at=stamp(),
                total_batches=total_batches,
            )
            self._signals[job.id] = Event()
            self._queue.append(job.id)
            try:
                self.store.save(job, key=key)
            except BaseException:
                self._queue.remove(job.id)
                del self._signals[job.id]
                raise
            self._condition.notify()
            return job

    def submit_operation(self, request: OperationRequest) -> LiveSnapshot:
        """Reserve the sole operational slot without overlapping other work.

        Args:
            request: Incoming request or validated submission handled by this entry
                point.

        Returns:
            Bounded operation state and retained worker observations.

        Raises:
            AdmissionError: The operation cannot proceed under the above contract.
        """
        with self._condition:
            if self._closing or not self._healthy:
                raise AdmissionError("coordinator_unavailable", 503)
            if self._operation is not None or self._signals or self._import_reserved:
                raise AdmissionError("workload_busy", 409)
            manifest = self.resolve_manifest(request.dataset_id)
            if (
                request.mode == "full-calibration"
                and len(manifest.entries) > FULL_MAX_FILES
            ):
                raise AdmissionError("resource_limit", 422)
            if request.mode != "reuse":
                manifest.limits.check_output(request.transform(), len(manifest.entries))
            identifier = str(uuid4())
            live = LiveTelemetry(
                identifier,
                request.mode,
                manifest.sha256,
                len(manifest.entries),
                dataset_id=request.dataset_id,
                requested_workers=request.workers,
                source_calibration_id=request.calibration_id,
                operation=request.operation if request.mode == "manual" else None,
            )
            self._operation = OperationalJob(request, manifest, live)
            self._operational_snapshots[identifier] = live
            if len(self._operational_snapshots) > RETAINED_OPERATIONS:
                del self._operational_snapshots[next(iter(self._operational_snapshots))]
            self._condition.notify()
            return live.snapshot()

    def retained_operations(self) -> tuple[RetainedOperation, ...]:
        """List the bounded in-memory snapshot catalog in reverse admission order."""
        with self._condition:
            runs = tuple(reversed(self._operational_snapshots.values()))
        return tuple(run.retained_operation() for run in runs)

    def _get_operation(self, identifier: str) -> LiveTelemetry:
        """Find a retained live operation or report why no snapshot can be served.

        Args:
            identifier: ID of the active or retained operational run.

        Raises:
            AdmissionError: The operation cannot proceed under the above contract.
        """
        live = self._operational_snapshots.get(identifier)
        if live is None:
            raise AdmissionError("operation_unavailable", 404)
        if (
            self._operation is not None
            and self._operation.telemetry is live
            and not self._healthy
        ):
            raise AdmissionError("operation_unavailable", 503)
        return live

    def operation(self, identifier: str, after: int | None) -> LiveSnapshot:
        """Poll a retained execution without reserving resources for the reader.

        Args:
            identifier: ID of the operational run to poll.
            after: Last observed sequence cursor. None requests the current retained
                view.

        Returns:
            Bounded operation state and retained worker observations.
        """
        with self._condition:
            live = self._get_operation(identifier)
        return live.snapshot(after)

    def cancel_operation(self, identifier: str) -> LiveSnapshot:
        """Cancel a queued operation or request cooperative drain of active work.

        Args:
            identifier: ID of the operational run to request cancellation for.

        Returns:
            Bounded operation state and retained worker observations.
        """
        with self._condition:
            live = self._get_operation(identifier)
            if live.request_cancel():
                self._operation = None
        return live.snapshot()

    def get(self, identifier: str) -> Job:
        """Read durable status, reporting an unavailable consumer honestly.

        Args:
            identifier: Identifier of the job or import record being looked up or
                updated.

        Returns:
            The accepted, updated, or retained job document.

        Raises:
            AdmissionError: The operation cannot proceed under the above contract.
        """
        with self._condition:
            job = self.store.get(identifier)
            if job is None:
                raise AdmissionError("job_not_found", 404)
            if job.state not in TERMINAL and not self._healthy:
                raise AdmissionError("coordinator_unavailable", 503)
            return job

    def cancel(self, identifier: str) -> Job:
        """Cancel queued work immediately, or request a stop after the active batch.

        Args:
            identifier: Identifier of the job or import record being looked up or
                updated.

        Returns:
            The accepted, updated, or retained job document.

        Raises:
            AdmissionError: The operation cannot proceed under the above contract.
        """
        with self._condition:
            job = self.store.get(identifier)
            if job is None:
                raise AdmissionError("job_not_found", 404)
            if job.state in TERMINAL:
                return job
            if not self._healthy and not self._closing:
                raise AdmissionError("coordinator_unavailable", 503)
            signal = self._signals.get(identifier)
            if signal is None:
                raise AdmissionError("coordinator_unavailable", 503)
            updated = job.model_copy(update={"cancel_requested": True})
            if job.state == "QUEUED":
                updated = updated.model_copy(
                    update={"state": "CANCELLED", "ended_at": stamp()}
                )
            self.store.save(updated)
            signal.set()
            if job.state == "QUEUED":
                self._queue.remove(identifier)
                del self._signals[identifier]
            return updated

    def close(self) -> None:
        """Stop admission, cancel waiting jobs, then drain the active child pool.

        Raises:
            DatasetImportError: The operation cannot proceed under the above contract.
        """
        with self._condition:
            self._closing = True
            for signal in self._signals.values():
                signal.set()
            if (
                self._operation is not None
                and self._operation.telemetry.request_cancel()
            ):
                self._operation = None
            self._condition.notify_all()
            session = self.import_session
        if session is not None:
            try:
                session.cancel()
            except DatasetImportError:
                logger.warning("Import cancellation persistence failed during shutdown")
            if not session.done.wait(
                timeout=self.settings.import_limits.image_seconds + 15
            ):
                raise DatasetImportError("worker_unavailable", 503)
            # The request owner has finished. Retry a previously failed reap
            # before releasing storage ownership or admitting another owner.
            if session.process is not None:
                session.close()
                self.release_import(session)
        try:
            with self._condition:
                for identifier in tuple(self._signals):
                    self.cancel(identifier)
        finally:
            # Joining before closing storage also covers partial shutdown failures.
            if self._thread is not None and self._thread.ident is not None:
                self._thread.join()
            self.store.close()
            if hasattr(self, "catalog"):
                self.catalog.close()

    def begin_import(
        self, identifier: str, digest: str, boundary: str
    ) -> Session | Operation:
        """Persist and attach the owner before helper startup can block or fail.

        Args:
            identifier: Operation ID supplied by the uploader for reservation or replay.
            digest: Expected SHA-256 digest for the bytes or metadata under validation.
            boundary: Multipart framing boundary for the admitted upload.

        Raises:
            DatasetImportError: The operation cannot proceed under the above contract.
        """
        with self._condition:
            previous = self.catalog.replay(identifier, digest)
            if previous is not None:
                return previous
            if self._closing or not self._healthy:
                raise DatasetImportError("coordinator_unavailable", 503)
            if self._signals or self._queue or self._operation is not None:
                raise DatasetImportError("workload_busy", 409)
            if self._import_reserved:
                raise DatasetImportError("import_busy", 429)
            if "import-" + identifier.replace("-", "") in self.settings.datasets:
                raise DatasetImportError("dataset_id_conflict", 409)
            session = Session(self.catalog, identifier, digest, boundary)
            self.import_session = session
            self._import_reserved = True
            return session

    def release_import(self, session: Session) -> None:
        """Fail closed when the request finishes without confirming helper exit.

        Args:
            session: Owned import helper session for the operation.

        Raises:
            RuntimeError: Import owner does not match.
        """
        with self._condition:
            if self.import_session is not session:
                raise RuntimeError("Import owner does not match")
            if session.process is not None:
                self._healthy = False
                self._condition.notify_all()
                return
            self.import_session = None
            self._import_reserved = False
            self._condition.notify_all()

    def cancel_import(self, identifier: str) -> Operation:
        """Serialize cancellation with durable admission and session attachment.

        Args:
            identifier: Operation ID of the managed import to request cancellation for.

        Returns:
            Import state and the evidence retained for that operation.
        """
        with self._condition:
            session = self.import_session
            if session is not None and session.identifier == identifier:
                return session.cancel()
            operation = self.catalog.get(identifier)
            if operation.state in IMPORT_TERMINAL:
                return operation
            return self.catalog.update(
                operation.model_copy(update={"cancel_requested": True})
            )

    def resolve_manifest(
        self, identifier: str, expected: str | None = None
    ) -> DatasetManifest:
        """Resolve frozen environment or durable managed identity, never rediscover.

        Args:
            identifier: Allowlisted or catalog dataset ID to resolve.
            expected: Expected identity or comparison value for validation.

        Returns:
            The validated ordered manifest and its input identity.

        Raises:
            AdmissionError: The operation cannot proceed under the above contract.
        """
        manifest = self._manifests.get(identifier) or self.catalog.manifest(identifier)
        if manifest is None or (expected is not None and manifest.sha256 != expected):
            raise AdmissionError("dataset_unavailable", 404)
        return manifest

    def _next_job(self) -> OperationalJob | tuple[Job, Event] | None:
        """Choose and mark work for the consumer while it owns the condition lock.

        Returns:
            The matching result, or None when evidence is unavailable.

        Raises:
            RuntimeError: Accepted job disappeared.
        """
        with self._condition:
            self._condition.wait_for(
                lambda: (
                    bool(self._queue) or self._operation is not None or self._closing
                )
            )
            if self._closing:
                return None
            if self._operation is not None:
                self._operation.telemetry.start()
                return self._operation
            identifier = self._queue[0]
            job = self.store.get(identifier)
            if job is None:
                raise RuntimeError("Accepted job disappeared")
            job = job.model_copy(update={"state": "RUNNING", "started_at": stamp()})
            self.store.save(job)
            self._queue.popleft()
            return job, self._signals[identifier]

    def _execute_operation(self, job: OperationalJob) -> bool:
        """Drive the accepted operational run and settle its coordinator slot.

        Args:
            job: Admitted job and its frozen request.

        Returns:
            True when the check described above succeeds, otherwise False.
        """
        state, error = job.execute(self.directory)
        with self._condition:
            job.telemetry.finish(state, error)
            self._operation = None
            if state == "UNCONFIRMED":
                self._healthy = False
            return self._healthy

    def _work(self) -> None:
        """Run one job at a time; unconfirmed ownership closes admission."""
        try:
            while (job := self._next_job()) is not None:
                if isinstance(job, OperationalJob):
                    if not self._execute_operation(job):
                        return
                else:
                    self._execute(*job)
        except (sqlite3.Error, OSError, ValueError, RuntimeError):
            logger.warning("Job coordinator stopped unexpectedly; restart required")
        finally:
            with self._condition:
                self._healthy = False

    def _progress(self, identifier: str, record: RunRecord) -> None:
        """Commit only batch evidence already published outside the measured region.

        Args:
            identifier: Benchmark job ID that owns this retained batch record.
            record: Benchmark record associated with the planned step.

        Raises:
            RuntimeError: Active job disappeared.
        """
        with self._condition:
            job = self.store.get(identifier)
            if job is None:
                raise RuntimeError("Active job disappeared")
            self.store.save(
                job.model_copy(
                    update={
                        "completed_batches": job.completed_batches + 1,
                        "succeeded_images": job.succeeded_images
                        + (record.succeeded or 0),
                        "failed_images": job.failed_images + (record.failed or 0),
                        "unknown_batches": job.unknown_batches
                        + (record.succeeded is None),
                    }
                )
            )

    def _execute(self, job: Job, signal: Event) -> None:
        """Call the CLI's core, retaining safe failures and partial evidence.

        Args:
            job: Admitted job and its frozen request.
            signal: Settable cancellation event for the accepted job.

        Raises:
            RuntimeError: Active job disappeared.
        """
        parent = self.directory / job.id
        directory = parent / "experiment"
        owned = False
        result: Metrics | None = None
        error_code: str | None = None
        try:
            parent.mkdir(mode=0o700)
            owned = True
            experiment = run_experiment(
                self.resolve_manifest(job.request.dataset_id, job.manifest_sha256),
                directory,
                job.request.transform(),
                job.request.benchmark_config(),
                cancelled=signal.is_set,
                on_record=lambda record: self._progress(job.id, record),
            )
            result = Metrics.from_experiment(experiment)
        except BenchmarkCapacityError:
            error_code = "worker_capacity_unavailable"
        except (ValueError, OSError, WorkerExecutionError, psutil.Error):
            error_code = "execution_failure"
            if owned:
                result = self._recover_result(job, directory)
        state, error_code = _benchmark_outcome(result, error_code)
        with self._condition:
            current = self.store.get(job.id)
            if current is None:
                raise RuntimeError("Active job disappeared")
            updates: dict[str, object] = {
                "state": state,
                "ended_at": stamp(),
                "error_code": error_code,
            }
            if result is not None:
                records = result.experiment.records
                updates.update(
                    completed_batches=len(records),
                    succeeded_images=sum(record.succeeded or 0 for record in records),
                    failed_images=sum(record.failed or 0 for record in records),
                    unknown_batches=sum(record.succeeded is None for record in records),
                )
            self.store.save(current.model_copy(update=updates), result)
            del self._signals[job.id]

    def _recover_result(self, job: Job, directory: Path) -> Metrics | None:
        """Recover only matching evidence inside this attempt's owned namespace.

        Args:
            job: Admitted job and its frozen request.
            directory: Run or receipt directory associated with this operation.

        Returns:
            The matching result, or None when evidence is unavailable.
        """
        with suppress(BenchmarkError, OSError):
            experiment = read_experiment(directory / "runs.json")
            context = experiment.context
            manifest = self.resolve_manifest(
                job.request.dataset_id, job.manifest_sha256
            )
            if (
                context.manifest_sha256 == job.manifest_sha256
                and context.input_count == job.input_count
                and context.input_bytes == manifest.total_bytes
                and context.transform == job.request.transform()
                and experiment.config == job.request.benchmark_config()
            ):
                return Metrics.from_experiment(experiment)
        return None
