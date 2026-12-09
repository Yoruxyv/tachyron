# Copyright (c) 2026 Hans Valerie
"""Bounded observations of the coordinator-owned ledger and worker sessions."""

from collections import Counter, deque
from dataclasses import dataclass
from hashlib import sha256
from pathlib import Path
from threading import RLock
from time import monotonic, time
from typing import Literal
from uuid import uuid4

from tachyron.distributed.latency import Interval, distributions
from tachyron.distributed.provenance import Source, runtime_source
from tachyron.distributed.stream_observations import (
    DeliveryObservation,
    OfferObservation,
    StreamWindow,
)
from tachyron.processing.dataset import read_input
from tachyron.processing.models import DEFAULT_LIMITS
from tachyron.processing.processor import output_filename
from tachyron.remote.coordinator import Claim
from tachyron.remote.durable import DurableBatch
from tachyron.remote.ledger import Task
from tachyron.remote.storage import IntegrityError

WINDOW = 60
STALE_SECONDS = 12
Mode = Literal["batch", "stream"]
RunState = Literal[
    "idle",
    "starting",
    "running",
    "stopping",
    "stopped",
    "completed",
    "indeterminate",
    "unavailable",
]


@dataclass(frozen=True, slots=True)
class Result:
    """One immutable committed result reference with no public filesystem path."""

    path: Path
    size: int
    digest: str

    def read(self) -> bytes:
        """Read exactly the expected bytes or fail closed."""
        data = read_input(self.path.parent, self.path.name, DEFAULT_LIMITS)
        if len(data) != self.size or sha256(data).hexdigest() != self.digest:
            raise IntegrityError("Distributed result integrity failed")
        return data


@dataclass(frozen=True, slots=True)
class TaskObservation:
    """One observed ledger row, stripped of credentials and fencing tokens."""

    workload: str
    ordinal: int
    revision: int
    attempt: int
    state: str
    worker: str
    digest: str | None
    size_bytes: int | None
    owner_boot: str | None = None
    incarnation: str | None = None
    lease_until_ms: int | None = None


@dataclass(frozen=True, slots=True)
class WorkerObservation:
    """Authenticated worker activity observed by the coordinator."""

    identity: str
    incarnation: str | None
    capacity: int | None
    last_contact_age_seconds: float | None
    busy: bool | None
    status: str
    rss_bytes: int | None
    cpu_core_percent: float | None
    interval_seconds: float | None
    execution_samples: int | None
    rpc_samples: int | None
    rpc_elapsed_seconds: float | None
    transfer_bytes: int | None
    transfer_elapsed_seconds: float | None
    last_heartbeat_age_seconds: float | None = None
    measurements: dict[str, int] | None = None


def _retained_worker(
    worker: WorkerObservation, snapshot_age: float | None, source_status: str
) -> dict[str, object]:
    status = worker.status
    contact_age = worker.last_contact_age_seconds
    if worker.incarnation is not None:
        if source_status != "observed":
            status = source_status
        elif (
            contact_age is not None
            and snapshot_age is not None
            and contact_age + snapshot_age >= STALE_SECONDS
        ):
            status = "stale"
    return {
        "identity": worker.identity,
        "status": status,
        "busy": worker.busy if status == "observed" else None,
    }


@dataclass(frozen=True, slots=True)
class Sample:
    """One raw counter sample within a single observer clock scope."""

    elapsed_seconds: float
    observed_at_unix_seconds: float
    committed_successes: int | None
    observed_terminal: int | None
    broker_deliveries_observed: int
    repeated_deliveries_observed: int
    confirmed_logical_ingress_observed: int
    broker_pending: int | None


@dataclass(frozen=True, slots=True)
class Transition:
    """Raw observer-clock evidence of an applied ledger transition."""

    workload: str
    boot: str
    ordinal: int
    elapsed_seconds: float
    observed_at_unix_seconds: float
    before_state: str
    after_state: str
    previous_owner_boot: str
    attempt: int
    revision: int
    worker: str
    clock_scope: str
    reason: str
    previous_revision: int
    previous_attempt: int
    owner_boot: str
    incarnation: str
    lease_until_ms: int


@dataclass(frozen=True, slots=True)
class StaleUpload:
    """A known authenticated upload refused because its claim is no longer active."""

    workload: str
    ordinal: int
    boot: str
    clock_scope: str
    elapsed_seconds: float
    worker: str
    incarnation: str
    attempt: int
    current_revision: int
    current_attempt: int
    status: str = "FAILED_PRECONDITION"


@dataclass(frozen=True, slots=True)
class Release:
    """Dispatch release after durable admission on a specific coordinator boot."""

    workload: str
    boot: str
    elapsed_seconds: float


class Observations:
    """Keep bounded per-run rows and samples without changing ledger ownership."""

    def __init__(
        self, mode: Mode, workers: tuple[str, ...], deployment_id: str | None = None
    ) -> None:
        self.mode: Mode = mode
        self.deployment_id = deployment_id
        self.enrolled = workers
        self.state: RunState = "idle"
        self.lock = RLock()
        self.boot = uuid4().hex
        self.started = monotonic()
        self.stream_window = StreamWindow(self.started) if mode == "stream" else None
        self.sampled: float | None = None
        self.sampled_at: float | None = None
        self.read_unconfirmed = False
        self.rows: dict[tuple[str, int], TaskObservation] = {}
        self.results: dict[tuple[str, int], Result] = {}
        self.workers: tuple[WorkerObservation, ...] = ()
        self.workers_sampled: tuple[float, float] | None = None
        self.samples: deque[Sample] = deque(maxlen=WINDOW)
        self.transitions: deque[Transition] = deque(maxlen=256)
        self.stale_uploads: deque[StaleUpload] = deque(maxlen=48)
        self.transition_count = 0
        self.stale_upload_count = 0
        self.releases: deque[Release] = deque(maxlen=256)
        self.worker_samples: deque[tuple[float, tuple[WorkerObservation, ...]]] = deque(
            maxlen=WINDOW
        )
        self.offers: set[str] = set()
        self.seen: set[str] = set()
        self.deliveries = 0
        self.replays = 0
        self.broker: dict[str, int | None] | None = None
        self.broker_at: float | None = None
        self.broker_sampled_at: float | None = None
        self.backlog_audit: dict[str, object] | None = None
        self.intervals: deque[Interval] = deque(maxlen=256)
        self.offer_starts: dict[str, float] = {}
        self.terminal_at: dict[str, float] = {}
        self.paired: set[str] = set()
        self.batch_requested: float | None = None

    def observe(self, batch: DurableBatch) -> None:
        """Copy confirmed task revisions and enrolled session observations."""
        with batch.lock:
            rows = [
                TaskObservation(
                    batch.batch,
                    ordinal,
                    task.revision,
                    task.attempt,
                    task.state,
                    task.worker,
                    task.digest or None,
                    task.size if task.digest else None,
                    task.boot or None,
                    task.incarnation or None,
                    task.lease_until_ms or None,
                )
                for ordinal, task in batch.tasks.items()
            ]
            files = {
                (row.workload, row.ordinal): Result(
                    batch.volume.results
                    / output_filename(batch.entries[row.ordinal].relative_path),
                    row.size_bytes,
                    row.digest,
                )
                for row in rows
                if row.state == "succeeded"
                and row.digest is not None
                and row.size_bytes is not None
            }
            captured = (monotonic(), time())
            workers = tuple(
                self._worker(identity, batch, captured[0]) for identity in self.enrolled
            )
        with self.lock:
            self.rows.update({(row.workload, row.ordinal): row for row in rows})
            self.results.update(files)
            self.workers = workers
            self.workers_sampled = captured
            self.sampled = monotonic()
            self.sampled_at = time()
            self.read_unconfirmed = False
            self._sample()

    def unconfirmed_read(self) -> None:
        """Surface a failed probe without interrupting unrelated task ownership."""
        with self.lock:
            self.read_unconfirmed = True
            self._sample()

    def release(self, batch: DurableBatch) -> None:
        """Record when an admitted workload first becomes eligible for dispatch."""
        with self.lock:
            self.releases.append(
                Release(batch.batch, batch.boot, monotonic() - self.started)
            )

    def transition(
        self,
        workload: str,
        boot: str,
        ordinal: int,
        before: Task,
        after: Task,
        reason: str,
    ) -> None:
        """Record task state and worker replacement without exposing fences."""
        with self.lock:
            self.transition_count += 1
            self.transitions.append(
                Transition(
                    workload,
                    boot,
                    ordinal,
                    monotonic() - self.started,
                    time(),
                    before.state,
                    after.state,
                    before.boot,
                    after.attempt,
                    after.revision,
                    after.worker,
                    self.boot,
                    reason,
                    before.revision,
                    before.attempt,
                    after.boot,
                    after.incarnation,
                    after.lease_until_ms,
                )
            )

    def stale_upload(
        self, workload: str, boot: str, ordinal: int, claim: Claim, current: Task
    ) -> None:
        """Record a refused upload from a recognized claim without credentials."""
        with self.lock:
            self.stale_upload_count += 1
            self.stale_uploads.append(
                StaleUpload(
                    workload,
                    ordinal,
                    boot,
                    self.boot,
                    monotonic() - self.started,
                    claim.worker,
                    claim.incarnation,
                    claim.attempt,
                    current.revision,
                    current.attempt,
                )
            )

    def record_offer(
        self, key: str, started: float, status: str, *, first: bool
    ) -> None:
        """Record the API handler interval and pair first acceptance with completion."""
        with self.lock:
            end = monotonic() - self.started if status == "accepted" else None
            if first or status != "accepted":
                self.intervals.append(
                    Interval(
                        "api_offer_to_puback",
                        self.boot,
                        started,
                        end,
                        None if end is not None else status,
                    )
                )
            if first and len(self.offer_starts) < 128:
                self.offer_starts[key] = started
                self._pair(key)

    def confirmed_terminal(self, key: str) -> None:
        """Pair only an observed terminal outcome within this observer lifetime."""
        with self.lock:
            if len(self.terminal_at) < 256:
                self.terminal_at.setdefault(key, monotonic() - self.started)
                self._pair(key)

    def _pair(self, key: str) -> None:
        begin, end = self.offer_starts.get(key), self.terminal_at.get(key)
        if begin is not None and end is not None and key not in self.paired:
            self.intervals.append(
                Interval(
                    "api_offer_to_confirmed_terminal",
                    self.boot,
                    begin,
                    end if end >= begin else None,
                    None if end >= begin else "terminal_predates_offer",
                )
            )
            self.paired.add(key)

    def batch_finished(self, *, verified: bool) -> None:
        """Close a batch start interval on the same API process clock."""
        with self.lock:
            if self.batch_requested is None:
                return
            self.intervals.append(
                Interval(
                    "api_batch_start_to_finished",
                    self.boot,
                    self.batch_requested,
                    monotonic() - self.started if verified else None,
                    None if verified else "incomplete_or_unconfirmed",
                )
            )
            self.batch_requested = None

    def _claim_intervals(self) -> list[Interval]:
        rows: list[Interval] = []
        release = {
            (row.workload, row.boot): row.elapsed_seconds for row in self.releases
        }
        ready: dict[tuple[str, str, int], float] = {}
        for row in self.transitions:
            key = (row.workload, row.boot, row.ordinal)
            if row.after_state == "queued":
                ready[key] = row.elapsed_seconds
                continue
            if row.before_state != "queued" or row.after_state != "active":
                continue
            if row.attempt == 1:
                kind, begin = "release_to_first_claim", release.get(key[:2])
            else:
                kind, begin = "retry_ready_to_claim", ready.get(key)
            rows.append(
                Interval(
                    kind,
                    self.boot,
                    begin,
                    row.elapsed_seconds,
                    None if begin is not None else "boundary_not_observed",
                )
            )
        return rows

    def _latency_rows(self) -> list[Interval]:
        awaiting_terminal = (
            Interval(
                "api_offer_to_confirmed_terminal",
                self.boot,
                started,
                None,
                "terminal_not_observed",
            )
            for key, started in self.offer_starts.items()
            if key not in self.paired
        )
        return [*self.intervals, *self._claim_intervals(), *awaiting_terminal]

    @staticmethod
    def _worker(identity: str, batch: DurableBatch, now: float) -> WorkerObservation:
        session = batch.sessions.get(identity)
        if session is None:
            return WorkerObservation(
                identity,
                None,
                None,
                None,
                None,
                "unavailable",
                None,
                None,
                None,
                None,
                None,
                None,
                None,
                None,
            )
        age = now - session.last_contact
        metrics = session.metrics
        return WorkerObservation(
            identity,
            session.incarnation,
            1,
            age,
            session.claim is not None and session.claim.state == "active",
            "stale" if age >= STALE_SECONDS else "observed",
            metrics.get("rss_bytes"),
            metrics.get("cpu_core_milli_percent", 0) / 1000
            if "cpu_core_milli_percent" in metrics
            else None,
            metrics.get("interval_us", 0) / 1e6 if "interval_us" in metrics else None,
            metrics.get("execution_samples"),
            metrics.get("rpc_samples"),
            metrics.get("rpc_elapsed_us", 0) / 1e6
            if "rpc_elapsed_us" in metrics
            else None,
            metrics.get("transfer_bytes"),
            metrics.get("transfer_elapsed_us", 0) / 1e6
            if "transfer_elapsed_us" in metrics
            else None,
            None if session.last_heartbeat is None else now - session.last_heartbeat,
            metrics or None,
        )

    def delivery(self, key: str) -> None:
        """Count actual decoded live deliveries independently of ledger outcomes."""
        with self.lock:
            self.deliveries += 1
            self.replays += int(key in self.seen)
            if len(self.seen) < 256:
                self.seen.add(key)
            self._sample()

    def stream_event(self, event: OfferObservation | DeliveryObservation) -> None:
        """Record an actual producer or consumer boundary from this observer."""
        with self.lock:
            if self.stream_window is not None:
                self.stream_window.record(event)

    def ingress(self, key: str) -> None:
        """Record a distinct confirmed offer through this API process."""
        with self.lock:
            if len(self.offers) < 128:
                self.offers.add(key)
            self._sample()

    def broker_sample(self, values: dict[str, int | None] | None) -> None:
        """Publish a bounded broker observation from the consumer connection."""
        with self.lock:
            self.broker = values
            self.broker_at = monotonic()
            self.broker_sampled_at = time() if values is not None else None
            self._sample()

    def _sample(self) -> None:
        at = monotonic() - self.started
        if self.samples and at - self.samples[-1].elapsed_seconds < 1:
            return
        self.worker_samples.append((at, self.workers))
        states = Counter(row.state for row in self.rows.values())
        fresh = (
            self.sampled is not None
            and monotonic() - self.sampled < STALE_SECONDS
            and not self.read_unconfirmed
            and self.state not in ("starting", "unavailable", "indeterminate")
        )
        self.samples.append(
            Sample(
                at,
                time(),
                states["succeeded"] if fresh else None,
                sum(states.values()) - states["queued"] - states["active"]
                if fresh
                else None,
                self.deliveries,
                self.replays,
                len(self.offers),
                None if self.broker is None else self.broker["pending"],
            )
        )

    def retention_sample(self) -> dict[str, object] | None:
        """Copy bounded values for history, yielding to any live observation."""
        if not self.lock.acquire(blocking=False):
            return None
        try:
            now = monotonic()
            elapsed = now - self.started
            utc = time()
            ledger = self._ledger_status(
                None if self.sampled is None else now - self.sampled
            )
            broker = self._broker_status(now)
            sample = self.samples[-1] if self.samples else None
            workers = self.workers[:8]
            captured = self.workers_sampled
            snapshot_age = None if captured is None else now - captured[0]
            worker_status = self._ledger_status(snapshot_age)
            worker_at = None if captured is None else captured[1]
            broker_at = self.broker_sampled_at
            pending = (
                self.broker.get("pending")
                if broker == "observed" and self.broker
                else None
            )
            audit = self.backlog_audit
            state = self.state
        finally:
            self.lock.release()
        if not any(worker.incarnation is not None for worker in workers):
            worker_status = "unavailable"
        return {
            "type": "sample",
            "clock_scope": self.boot,
            "elapsed_seconds": elapsed,
            "observed_at_unix_seconds": utc,
            "state": state,
            "ledger": {
                "status": ledger,
                "coverage": "partial" if self.mode == "stream" else "bounded_roster",
                "counter_sample_utc": sample.observed_at_unix_seconds
                if sample
                else None,
                "observed_successes": sample.committed_successes
                if sample and ledger == "observed"
                else None,
                "observed_terminal": sample.observed_terminal
                if sample and ledger == "observed"
                else None,
            },
            "workers": {
                "status": worker_status,
                "source_utc": worker_at if worker_status != "unavailable" else None,
                "sessions": [
                    _retained_worker(worker, snapshot_age, worker_status)
                    for worker in workers
                ],
            },
            "broker": {"status": broker, "source_utc": broker_at, "pending": pending}
            if self.mode == "stream"
            else None,
            "backlog": {
                key: audit.get(key)
                for key in (
                    "status",
                    "observed_at_unix_seconds",
                    "logical_backlog",
                    "through_sequence",
                )
            }
            if audit is not None
            else None,
        }

    def result(self, workload: str, ordinal: int) -> Result | None:
        """Resolve a captured immutable reference by stable logical identity."""
        with self.lock:
            return self.results.get((workload, ordinal))

    def _ledger_status(self, age: float | None) -> str:
        if self.state == "indeterminate" or self.read_unconfirmed:
            return "indeterminate"
        if age is None:
            return "unavailable"
        if age >= STALE_SECONDS or self.state == "unavailable":
            return "stale"
        return "observed"

    def _broker_status(self, now: float) -> str:
        if self.broker is None:
            return "unavailable"
        if self.broker_at is not None and now - self.broker_at < STALE_SECONDS:
            return "observed"
        return "stale"

    def _backlog_source(self) -> Source:
        audit = self.backlog_audit or {}
        captured = audit.get("observed_at_unix_seconds")
        if isinstance(captured, (float, int)):
            coverage = (
                "audited_watermark" if audit["status"] == "verified" else "partial"
            )
            return Source(
                "historical",
                "paused_backlog_audit",
                "available",
                "not_applicable",
                captured,
                coverage,
            )
        if audit.get("status") == "indeterminate":
            return Source(
                "historical",
                "paused_backlog_audit",
                "indeterminate",
                "not_applicable",
                None,
                None,
                "unconfirmed_read",
            )
        return Source(
            "historical",
            "paused_backlog_audit",
            "unavailable",
            "not_applicable",
            None,
            None,
            "observation_missing",
        )

    def _provenance(self, now: float, captured: float) -> dict[str, object]:
        age = None if self.sampled is None else now - self.sampled
        ledger_status = self._ledger_status(age)
        ledger_coverage = "partial" if self.mode == "stream" else "bounded_roster"
        workers_observed = any(
            worker.incarnation is not None for worker in self.workers
        )
        return {
            "schema_version": 1,
            "deployment_id": self.deployment_id,
            "profile": self.mode,
            "observer_scope": self.boot,
            "captured_at_unix_seconds": captured,
            "sources": {
                "configuration": Source(
                    "configuration",
                    "operator_preview_config",
                    "available",
                    "not_applicable",
                    None,
                    "configured",
                ),
                "ledger": runtime_source(
                    "cassandra_task_ledger",
                    ledger_status,
                    self.sampled_at,
                    ledger_coverage,
                    self.deployment_id,
                ),
                "workers": runtime_source(
                    "authenticated_worker_sessions",
                    ledger_status,
                    self.sampled_at if workers_observed else None,
                    "bounded_sessions",
                    self.deployment_id,
                ),
                "broker": runtime_source(
                    "jetstream_consumer_and_stream",
                    self._broker_status(now),
                    self.broker_sampled_at,
                    "transport_counters",
                    self.deployment_id,
                ),
                "logical_backlog": self._backlog_source(),
                "node_resources": Source(
                    "runtime",
                    "container_cgroup_v2",
                    "unavailable",
                    "unknown",
                    None,
                    None,
                    "service_lifetime_unbound",
                ),
            },
        }

    def provenance(self) -> dict[str, object]:
        """Capture an identity-bound description without copying raw D5 samples."""
        with self.lock:
            return self._provenance(monotonic(), time())

    def summary(self, *, evidence: bool = False) -> dict[str, object]:
        """Copy the latest rows, coverage, and a bounded independently usable window."""
        with self.lock:
            now = monotonic()
            captured = time()
            age = None if self.sampled is None else now - self.sampled
            counts = Counter(row.state for row in self.rows.values())
            intervals = self._latency_rows()
            snapshot: dict[str, object] = {
                "version": 1,
                "mode": self.mode,
                "state": self.state,
                "clock_scope": self.boot,
                "ledger_status": self._ledger_status(age),
                "ledger_coverage": "partial"
                if self.mode == "stream"
                else "bounded_roster",
                "ledger_age_seconds": age,
                "observed_at_unix_seconds": captured,
                "states": dict(counts) if self.rows else None,
                "attempts": sum(row.attempt for row in self.rows.values())
                if self.rows
                else None,
                "retries": sum(max(0, row.attempt - 1) for row in self.rows.values())
                if self.rows
                else None,
                "enrolled": self.enrolled,
                "workers": self.workers,
                "broker_status": self._broker_status(now),
                "broker": self.broker,
                "broker_sampled_at_unix_seconds": self.broker_sampled_at,
                "logical_backlog": None
                if self.backlog_audit is None
                else {
                    key: value
                    for key, value in self.backlog_audit.items()
                    if key not in ("records", "variant_counts", "inventory")
                },
                "samples": list(self.samples),
                "latencies": distributions(intervals, self.boot),
                "rows": list(self.rows.values())
                if evidence
                else list(self.rows.values())[-32:],
            }
            if self.stream_window is not None:
                snapshot["stream_deployment_id"] = self.deployment_id
                snapshot["stream_counts"] = {
                    "deliveries": self.deliveries,
                    "repeated_logical_ids": self.replays,
                    "first_confirmations": len(self.offers),
                }
            if evidence:
                snapshot["provenance"] = self._provenance(now, captured)
                snapshot["transitions"] = list(self.transitions)
                snapshot["recovery"] = self._recovery_metadata(now, captured)
                snapshot["releases"] = list(self.releases)
                snapshot["worker_samples"] = list(self.worker_samples)
                snapshot["latency_intervals"] = intervals
                snapshot["logical_backlog"] = self.backlog_audit
                if self.stream_window is not None:
                    snapshot["stream_diagnostics"] = self._stream_metadata(
                        self.stream_window, now, captured, full=True
                    )
            return snapshot

    def _stream_metadata(
        self, window: StreamWindow, now: float, captured: float, *, full: bool
    ) -> dict[str, object]:
        return {
            "version": 1,
            "deployment_id": self.deployment_id,
            "clock_scope": self.boot,
            "observed_at_unix_seconds": captured,
            "broker_status": self._broker_status(now),
            "broker_sampled_at_unix_seconds": self.broker_sampled_at,
            **window.snapshot(full=full),
        }

    def stream_diagnostics(self) -> dict[str, object] | None:
        """Export the bounded stream activity from memory on operator request."""
        with self.lock:
            if self.stream_window is None:
                return None
            return self._stream_metadata(
                self.stream_window, monotonic(), time(), full=False
            )

    def _recovery_metadata(self, now: float, captured: float) -> dict[str, object]:
        age = None if self.sampled is None else now - self.sampled
        return {
            "version": 1,
            "deployment_id": self.deployment_id,
            "profile": self.mode,
            "clock_scope": self.boot,
            "observed_at_unix_seconds": captured,
            "ledger_status": self._ledger_status(age),
            "transitions_omitted": self.transition_count - len(self.transitions),
            "stale_uploads_omitted": self.stale_upload_count - len(self.stale_uploads),
            "stale_uploads": list(self.stale_uploads),
        }

    def recovery(self) -> dict[str, object]:
        """Read the current observer's bounded recovery window without I/O."""
        with self.lock:
            metadata = self._recovery_metadata(monotonic(), time())
            transitions = list(self.transitions)[-96:]
            refusals = list(self.stale_uploads)[-24:]
            return {
                **metadata,
                "transitions": transitions,
                "transitions_omitted": self.transition_count - len(transitions),
                "stale_uploads": refusals,
                "stale_uploads_omitted": self.stale_upload_count - len(refusals),
                "rows": list(self.rows.values())[-32:],
            }
