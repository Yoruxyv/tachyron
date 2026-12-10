# Copyright (c) 2026 Hans Valerie
"""Bounded, same-volume recovery and durable scheduling for authenticated workers."""

import time
from collections.abc import Callable, Mapping
from dataclasses import replace
from pathlib import Path
from uuid import uuid4

import grpc
from google.protobuf.struct_pb2 import Struct
from typing_extensions import override

from tachyron.processing import DatasetManifest, ManifestEntry, TransformConfig
from tachyron.processing.processor import output_filename
from tachyron.remote import wire
from tachyron.remote.calibration import CapacityCalibration
from tachyron.remote.coordinator import Batch, Claim, Session
from tachyron.remote.fenced import FencedLedger
from tachyron.remote.ledger import Ledger, Task
from tachyron.remote.output import validate_output
from tachyron.remote.replica import ReplicatedVolume
from tachyron.remote.storage import IntegrityError, Volume

_LEASE_SECONDS = 12
_MAX_ATTEMPTS = 3
_RETRY = frozenset(("worker_failed", "resource_limit", "cancelled"))
_STATES = frozenset(
    ("queued", "active", "cancelled", "exhausted", "succeeded", "image_failed")
)


def _candidate_name(ordinal: int, task: Task) -> str:
    return f"{ordinal}-{task.attempt}-{task.fence}.png"


def _validate_retained_task(task: Task) -> None:
    if (
        task.state not in _STATES
        or not 0 <= task.attempt <= _MAX_ATTEMPTS
        or task.revision < task.attempt
        or (task.state in ("active", "succeeded") and task.attempt == 0)
    ):
        raise ValueError("Invalid durable task state")
    if task.state == "succeeded" and (
        not wire.DIGEST.fullmatch(task.digest)
        or not 1 <= task.size <= wire.MAX_BYTES
        or len(task.fence) != 32
        or not all(character in "0123456789abcdef" for character in task.fence)
    ):
        raise IntegrityError("Invalid terminal candidate reference")


def verify_terminal_blob(
    volume: Volume, ordinal: int, task: Task, entry: ManifestEntry
) -> None:
    """Verify the immutable result reference and its published alias."""
    _validate_retained_task(task)
    if task.state == "succeeded":
        name = _candidate_name(ordinal, task)
        volume.verify(volume.candidates / name, task.size, task.digest)
        volume.verify_result(entry, task.size, task.digest)


def read_replicated_result(
    ledger: Ledger,
    volume: ReplicatedVolume,
    batch: str,
    ordinal: int,
    *,
    pipeline: str = wire.PIPELINE,
) -> bytes:
    """Read a committed result under the two original store locks."""
    if not volume.admitted:
        raise IntegrityError("The durable batch was not admitted")
    config = None if pipeline == wire.PIPELINE else wire.transform(pipeline)
    manifest, _, seal = volume.seal(batch, None, config, read_only=True)
    if not 0 <= ordinal < len(manifest.entries):
        raise IntegrityError("Result ordinal is outside the sealed roster")
    ledger.admit(batch, seal, resume=True)
    task = ledger.read_task(batch, ordinal)
    _validate_retained_task(task)
    if task.state != "succeeded":
        raise IntegrityError("The task has no committed result")
    return volume.read_committed(
        _candidate_name(ordinal, task),
        manifest.entries[ordinal],
        task.size,
        task.digest,
    )


class DurableBatch(Batch):
    """Dispatch one sealed workload. Cassandra is the task ownership authority."""

    def __init__(
        self,
        ledger: Ledger | FencedLedger,
        volume: Volume,
        batch: str,
        manifest: DatasetManifest | None,
        config: TransformConfig | None,
        workers: Mapping[str, str],
        *,
        output_budget: int | None = None,
        capacity_calibration: bool = False,
        on_transition: Callable[[str, str, int, Task, Task, str], None] | None = None,
        on_stale_upload: Callable[[str, str, int, Claim, Task], None] | None = None,
    ) -> None:
        retained, transform, seal = volume.seal(batch, manifest, config)
        self._initialize(retained, transform, volume.inputs, volume.candidates, workers)
        if output_budget is not None:
            self.limit = min(self.limit, output_budget)
        self.ledger = ledger
        self.volume = volume
        self.batch = batch
        self.boot = uuid4().hex
        self.halted = False
        self.on_transition = on_transition
        self.on_stale_upload = on_stale_upload
        self.entries = retained.entries
        self.ordinals = {entry.relative_path: i for i, entry in enumerate(self.entries)}
        self.deadlines: dict[str, float] = {}
        self.calibration = (
            CapacityCalibration(
                retained, transform, workers, self.boot, resumed=volume.admitted
            )
            if capacity_calibration
            else None
        )
        ledger.admit(batch, seal, resume=volume.admitted)
        self.tasks = ledger.recover(batch, len(self.entries), resume=volume.admitted)
        if not volume.admitted:
            volume.mark_admitted()
        if isinstance(volume, ReplicatedVolume):
            self._recover_replica_candidates(volume)
        self._recover()

    def _check_ownership(self) -> None:
        if self.halted:
            raise wire.IndeterminateError("Durable batch stopped for reconciliation")

    def _change(self, ordinal: int, reason: str, **changes: str | int) -> Task:
        self._check_ownership()
        before = self.tasks[ordinal]
        after = replace(before, revision=before.revision + 1, **changes)
        try:
            self.ledger.write(self.batch, ordinal, before, after)
        except wire.IndeterminateError:
            self.halted = True
            raise
        self.tasks[ordinal] = after
        if self.on_transition is not None:
            self.on_transition(self.batch, self.boot, ordinal, before, after, reason)
        return after

    def _record(self, ordinal: int, task: Task) -> None:
        self.results[self.entries[ordinal].relative_path] = (task.state, task.worker)

    def _confirm_task(self, ordinal: int) -> None:
        try:
            if self.ledger.read_task(self.batch, ordinal) != self.tasks[ordinal]:
                raise wire.IndeterminateError("Authoritative task revision changed")
        except wire.IndeterminateError:
            self.halted = True
            raise

    @override
    def _offer(self, claim: Claim) -> Struct:
        if isinstance(self.ledger, FencedLedger):
            self._confirm_task(self.ordinals[claim.entry.relative_path])
        return super()._offer(claim)

    def confirmed_outcome(self, ordinal: int) -> Task | None:
        """Verify a terminal row and its published bytes before external acknowledgement."""
        with self.lock:
            self._check_ownership()
            task = self.ledger.read_task(self.batch, ordinal)
            if task != self.tasks[ordinal]:
                raise wire.IndeterminateError(
                    "Task revision changed during acknowledgement"
                )
            if task.state in ("queued", "active"):
                return None
            verify_terminal_blob(self.volume, ordinal, task, self.entries[ordinal])
            return task

    def _recover(self) -> None:
        # Called only with exclusive ownership of the original volume and a
        # complete serial view. Previous boot IDs cannot renew or publish.
        self.pending.clear()
        committed: dict[str, int] = {}
        visible: set[str] = set()
        self.cancelled = self.volume.cancelled
        for ordinal in sorted(self.tasks):
            task = self.tasks[ordinal]
            _validate_retained_task(task)
            if task.state == "succeeded":
                name = _candidate_name(ordinal, task)
                self.volume.verify(
                    self.volume.candidates / name, task.size, task.digest
                )
                self.volume.verify_result(
                    self.entries[ordinal], task.size, task.digest, missing_ok=True
                )
                self.spool_bytes += task.size
                committed[name] = ordinal
                visible.add(output_filename(self.entries[ordinal].relative_path))
            elif task.state in ("queued", "active") and self.cancelled:
                task = self._change(
                    ordinal, "recovered_cancellation", state="cancelled"
                )
            elif task.state == "queued" and self.entries[ordinal].size_bytes == 0:
                task = self._change(ordinal, "invalid_input", state="image_failed")
            elif task.state == "active":
                task = self._change(
                    ordinal, "coordinator_recovery", state=self._retry_state(task)
                )
            if task.state == "queued":
                self.pending.append(self.entries[ordinal])
            else:
                self._record(ordinal, task)
        if self.spool_bytes > self.limit:
            raise ValueError("Committed results exceed durable spool budget")
        self.volume.audit_results(visible)
        for name, ordinal in committed.items():
            task = self.tasks[ordinal]
            self.volume.expose(
                self.volume.candidates / name,
                self.entries[ordinal],
                task.size,
                task.digest,
            )
        self.volume.cleanup(self.volume.candidates, set(committed))

    def _recover_replica_candidates(self, volume: ReplicatedVolume) -> None:
        committed: dict[str, tuple[ManifestEntry, int, str]] = {}
        for ordinal, task in self.tasks.items():
            _validate_retained_task(task)
            if task.state == "succeeded":
                committed[_candidate_name(ordinal, task)] = (
                    self.entries[ordinal],
                    task.size,
                    task.digest,
                )
        if sum(size for _, size, _ in committed.values()) > self.limit:
            raise IntegrityError("Committed results exceed the per-store spool budget")
        volume.recover_replicas(committed)

    @staticmethod
    def _retry_state(task: Task) -> str:
        return "queued" if task.attempt < _MAX_ATTEMPTS else "exhausted"

    @override
    def _assign(self, worker: str, session: Session) -> Claim:
        entry = self.pending[0]
        ordinal = self.ordinals[entry.relative_path]
        expiry = time.monotonic() + _LEASE_SECONDS
        task = self._change(
            ordinal,
            "claimed",
            state="active",
            attempt=self.tasks[ordinal].attempt + 1,
            fence=uuid4().hex,
            worker=worker,
            incarnation=session.incarnation,
            session=session.token,
            boot=self.boot,
            lease_until_ms=int((time.time() + _LEASE_SECONDS) * 1000),
        )
        self.pending.popleft()
        self.deadlines[task.fence] = expiry - _LEASE_SECONDS + wire.ATTEMPT_SECONDS
        claim = Claim(
            entry,
            task.fence,
            worker,
            session.token,
            expiry,
            attempt=task.attempt,
            incarnation=task.incarnation,
        )
        if self.calibration is not None:
            self.calibration.claimed(claim, self.sessions, time.monotonic())
        return claim

    @override
    def register(self, request: Struct, context: grpc.ServicerContext) -> Struct:
        """Observe accepted membership changes without consulting the advisory."""
        if self.calibration is None:
            return super().register(request, context)
        with self.lock:
            response = super().register(request, context)
            self.calibration.membership(self.sessions)
            return response

    def calibration_report(self, *, stopped: bool) -> dict[str, object] | None:
        """Return opt-in diagnostics for this run after the listener closes."""
        with self.lock:
            if self.calibration is None:
                return None
            return self.calibration.report(
                self.sessions, time.monotonic(), stopped=stopped or self.halted
            )

    def _owned(self, claim: Claim) -> tuple[int, Task]:
        ordinal = self.ordinals[claim.entry.relative_path]
        task = self.tasks[ordinal]
        if (
            task.state != "active"
            or task.fence != claim.token
            or task.boot != self.boot
            or task.worker != claim.worker
            or task.session != claim.session
        ):
            raise wire.RejectedError(grpc.StatusCode.FAILED_PRECONDITION, "Stale claim")
        return ordinal, task

    @override
    def _renew(self, _claim: Claim) -> None:
        claim = _claim
        now = time.monotonic()
        if now >= claim.expires:
            self._settle(claim, "indeterminate")
            return
        ordinal, _ = self._owned(claim)
        expiry = min(now + _LEASE_SECONDS, self.deadlines[claim.token])
        if expiry > claim.expires:
            self._change(
                ordinal,
                "lease_renewed",
                lease_until_ms=int((time.time() + expiry - now) * 1000),
            )
            claim.expires = expiry
        elif isinstance(self.ledger, FencedLedger):
            self._confirm_task(ordinal)

    def _settled(self, ordinal: int, task: Task, claim: Claim, receipt: str) -> None:
        claim.state = receipt
        if self.calibration is not None:
            self.calibration.attempt_outcome(receipt)
        self.deadlines.pop(claim.token)
        if task.state == "queued":
            self.pending.append(claim.entry)
        else:
            self._record(ordinal, task)

    @override
    def _settle(
        self, claim: Claim, state: str, digest: str = "", size: int = 0
    ) -> None:
        ordinal, before = self._owned(claim)
        if self.cancelled:
            result = "cancelled"
            reason = "operator_cancelled"
        elif state in _RETRY or state == "indeterminate":
            result = self._retry_state(before)
            reason = "lease_expired" if state == "indeterminate" else state
        else:
            result = reason = state
        task = self._change(ordinal, reason, state=result, digest=digest, size=size)
        self._settled(ordinal, task, claim, state)
        claim.digest = digest
        claim.size = size

    @override
    def _expire(self) -> None:
        self._check_ownership()
        super()._expire()

    @override
    def _publish(
        self,
        claim: Claim,
        candidate: Path,
        size: int,
        digest: str,
        context: grpc.ServicerContext,
    ) -> None:
        validate_output(candidate, self.config)
        with self.lock:
            try:
                self._active(claim)
            except wire.RejectedError as error:
                self._upload_rejected(claim, error)
                raise
            if not context.is_active():
                raise wire.RejectedError(
                    grpc.StatusCode.CANCELLED, "Upload cancelled before publication"
                )
            ordinal, task = self._owned(claim)
            item = self._prepare_output(
                claim, candidate, _candidate_name(ordinal, task), size, digest, context
            )
            # Keep the candidate on uncertain writes so restart can reconcile it.
            self._settle(claim, "succeeded", digest, size)
            try:
                self.volume.expose(item, claim.entry, size, digest)
            except (OSError, ValueError) as error:
                self.halted = True
                raise wire.IndeterminateError(
                    "Committed result requires recovery"
                ) from error
            if self.calibration is not None:
                self.calibration.exposed(claim, self.sessions, time.monotonic())

    def _prepare_output(
        self,
        claim: Claim,
        staged: Path,
        name: str,
        size: int,
        digest: str,
        context: grpc.ServicerContext,
    ) -> Path:
        volume = self.volume
        try:
            item = volume.prepare_candidate(staged, name, size, digest)
            if context.is_active() and time.monotonic() < claim.expires:
                return item
            if isinstance(volume, ReplicatedVolume):
                volume.discard_uncommitted(item)
            else:
                item.unlink()
        except (OSError, IntegrityError) as error:
            if not isinstance(volume, ReplicatedVolume):
                raise
            self.halted = True
            raise wire.IndeterminateError(
                "Both result stores must verify before publication"
            ) from error
        raise wire.RejectedError(
            grpc.StatusCode.CANCELLED, "Upload expired before ledger publication"
        )

    @override
    def _reserve(self, claim: Claim, size: int, digest: str) -> Struct | None:
        self._check_ownership()
        try:
            receipt = super()._reserve(claim, size, digest)
        except wire.RejectedError as error:
            self._upload_rejected(claim, error)
            raise
        if receipt is not None:
            ordinal = self.ordinals[claim.entry.relative_path]
            name = _candidate_name(ordinal, self.tasks[ordinal])
            try:
                if isinstance(self.ledger, FencedLedger):
                    self._confirm_task(ordinal)
                elif (
                    isinstance(self.volume, ReplicatedVolume)
                    and self.ledger.read_task(self.batch, ordinal)
                    != self.tasks[ordinal]
                ):
                    self.halted = True
                    raise wire.IndeterminateError("Committed task revision changed")
                self.volume.verify(self.volume.candidates / name, size, digest)
                self.volume.verify_result(claim.entry, size, digest)
            except (OSError, IntegrityError) as error:
                self.halted = True
                raise wire.RejectedError(
                    grpc.StatusCode.DATA_LOSS,
                    "Committed result failed integrity verification",
                ) from error
        return receipt

    def _upload_rejected(self, claim: Claim, error: wire.RejectedError) -> None:
        if (
            self.on_stale_upload is None
            or error.status != grpc.StatusCode.FAILED_PRECONDITION
        ):
            return
        ordinal = self.ordinals[claim.entry.relative_path]
        self.on_stale_upload(self.batch, self.boot, ordinal, claim, self.tasks[ordinal])

    @override
    def cancel(self) -> None:
        """Persist a cancellation intent and stop each still nonterminal task."""
        with self.lock:
            self._check_ownership()
            if isinstance(self.ledger, FencedLedger):
                self.ledger.verify_owner(self.batch)
            try:
                self.volume.mark_cancelled()
            except OSError as error:
                self.halted = True
                raise wire.IndeterminateError(
                    "Cancellation intent could not be synced"
                ) from error
            self.cancelled = True
            while self.pending:
                entry = self.pending[0]
                ordinal = self.ordinals[entry.relative_path]
                self._record(
                    ordinal,
                    self._change(ordinal, "operator_cancelled", state="cancelled"),
                )
                self.pending.popleft()
            for session in self.sessions.values():
                claim = session.claim
                if claim and claim.state == "active":
                    self._settle(claim, "cancelled")
