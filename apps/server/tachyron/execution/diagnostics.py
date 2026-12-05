# Copyright (c) 2026 Hans Valerie
"""Path-free summaries of acknowledged work and observed lifecycle evidence."""

from collections import Counter
from collections.abc import Iterable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Literal, get_args

from tachyron.execution.live import LiveSnapshot, State
from tachyron.execution.models import ExecutionResult
from tachyron.execution.reuse import CalibrationErrorCode
from tachyron.execution.storage import _array, _integer, _object, inspect_execution
from tachyron.execution.telemetry_storage import _validated_telemetry
from tachyron.processing.dataset import dataset_root
from tachyron.processing.models import ErrorCode, PipelineId

_INPUT_CODES = {"input_changed", "invalid_image", "unsupported_image"}
_IMAGE_CODES = frozenset(get_args(ErrorCode))
_RUN_CODES = (
    _IMAGE_CODES
    | frozenset(get_args(CalibrationErrorCode))
    | {
        "adaptive_failure",
        "execution_unconfirmed",
        "fallback_resource_limit",
        "image_failure",
        "operation_failure",
        "receipt_failure",
        "worker_failure",
        "workload_busy",
    }
)
Scope = Literal["calibration", "execution"]
TelemetryStatus = Literal[
    "best_effort", "incomplete", "missing", "invalid", "unavailable", "not_started"
]


@dataclass(frozen=True, slots=True)
class ObservedExit:
    """A count of distinct observed worker instances with this exit code."""

    scope: Scope
    exit_code: int
    workers: int


@dataclass(frozen=True, slots=True)
class TelemetryEvidence:
    """Coverage qualifiers apply to observations independently of work counts."""

    status: TelemetryStatus
    event_window_evictions: int | None = None
    transport_dropped_lower_bound: int | None = None
    transport_loss_count_unquantified: bool | None = None
    transport_unavailable: bool | None = None
    observed_worker_exits: list[ObservedExit] = field(
        default_factory=list[ObservedExit]
    )


@dataclass(frozen=True, slots=True)
class DiagnosticSummary:
    """Versioned shareable data, built from a fixed set of fields and code values."""

    source: Literal["local_receipt", "live_snapshot"]
    state: State
    requested_workers: int | None
    cancel_requested: bool | None
    controller_exit: Literal["reported_by_operator", "not_established"]
    work: dict[str, int]
    error_code: str | None
    image_error_codes: dict[str, int] | None
    failure_kinds: list[str]
    telemetry: TelemetryEvidence
    notes: list[str]
    operation: PipelineId | None = None
    schema_version: Literal[1] = 1
    mode: Literal["worker-failure-diagnostics-v1"] = "worker-failure-diagnostics-v1"


def _safe_code(value: str | None) -> str | None:
    """Keep only an allowlisted run error code in the shareable summary.

    Args:
        value: Untrusted decoded value or candidate to validate.

    Returns:
        The matching text or code, or None when unavailable.
    """
    return value if value in _RUN_CODES else None


def _work(counts: dict[str, int], pending: int = 0) -> dict[str, int]:
    """Project known and unknown work into the diagnostic accounting fields.

    Args:
        counts: Known outcome counts from retained evidence.
        pending: Work for which the live report lacks a terminal outcome.
    """
    return {
        "acknowledged": counts["succeeded"] + counts["failed"],
        "succeeded": counts["succeeded"],
        "failed": counts["failed"],
        "unknown": counts["unknown"],
        "not_started": counts["not_started"],
        "pending": pending,
    }


def _failure_kinds(
    error: str | None, failed: int, image_codes: Iterable[str] = ()
) -> list[str]:
    """Classify supported failure categories from observed codes and failed outcomes.

    Args:
        error: Exception or error evidence handled at this boundary.
        failed: Number of observed failed inputs.
        image_codes: Image-level error codes retained from acknowledged outcomes.
    """
    kinds: list[str] = []
    if failed or error == "image_failure":
        kinds.append("image_failure")
    if error in _INPUT_CODES or _INPUT_CODES.intersection(image_codes):
        kinds.append("input_error")
    if error == "worker_failure":
        kinds.append("worker_failure")
    if error == "receipt_failure":
        kinds.append("receipt_failure")
    return kinds


def _observed_exits(
    observations: Iterable[tuple[Scope, str, dict[str, object]]],
) -> list[ObservedExit]:
    """Deduplicate observed worker exits by instance and aggregate their shareable exit
    codes.

    Args:
        observations: Retained worker observations to inspect or aggregate.
    """
    exits: dict[tuple[str, str], tuple[Scope, int]] = {}
    for scope, pool, worker in observations:
        instance, code = worker.get("instance_id"), worker.get("exit_code")
        if isinstance(instance, str) and type(code) is int and -(2**31) <= code < 2**32:
            exits[pool, instance] = (scope, code)
    return [
        ObservedExit(scope, code, count)
        for (scope, code), count in sorted(Counter(exits.values()).items())
    ]


def _receipt_telemetry(directory: Path, receipt: ExecutionResult) -> TelemetryEvidence:
    """Read retained telemetry when available and report missing, incomplete, or
    invalid observations.

    Args:
        directory: Run or receipt directory associated with this operation.
        receipt: Validated execution receipt used as the owner and accounting
            reference.
    """
    try:
        (directory / "telemetry.json").lstat()
    except FileNotFoundError:
        return TelemetryEvidence("missing")
    except OSError:
        return TelemetryEvidence("unavailable")
    if receipt.state == "UNCONFIRMED":
        return TelemetryEvidence("unavailable")
    try:
        snapshot = _validated_telemetry(directory, receipt)
    except (OSError, ValueError, KeyError, TypeError, OverflowError, RecursionError):
        return TelemetryEvidence("invalid")
    return TelemetryEvidence(
        status=(
            "incomplete"
            if snapshot["coverage"] == "best_effort_with_gaps"
            else "best_effort"
        ),
        event_window_evictions=_integer(snapshot["event_window_evictions"]),
        transport_dropped_lower_bound=_integer(
            snapshot["transport_dropped_lower_bound"]
        ),
        transport_loss_count_unquantified=snapshot["transport_loss_count_unquantified"]
        is True,
        observed_worker_exits=_observed_exits(
            ("execution", receipt.execution_id, _object(worker))
            for worker in _array(snapshot["observed_workers"])
        ),
    )


_TELEMETRY_NOTES: dict[TelemetryStatus, str] = {
    "best_effort": "Worker telemetry is best effort. Delivery completeness is unverified.",
    "incomplete": "Worker telemetry has gaps from event eviction, transport loss or unavailable observations.",
    "missing": "No telemetry artifact was found. Collection may be disabled or publication incomplete.",
    "invalid": "The telemetry artifact could not be validated against the execution receipt.",
    "unavailable": "Worker telemetry was unavailable or could not be confirmed.",
    "not_started": "No worker pool had been admitted in this snapshot.",
}
_EXIT_NOTE = "Observed exit codes describe process exits and cannot establish the cause of a failure."


def diagnose_execution(
    directory: Path, *, controller_exited: bool = False
) -> DiagnosticSummary:
    """Inspect a fixed-worker execution directory without exporting receipt identities.

    Args:
        directory: Run or receipt directory associated with this operation.
        controller_exited: Whether the operator explicitly witnessed controller
            termination.

    Returns:
        Shareable failure and coverage evidence.
    """
    receipt = inspect_execution(directory)
    telemetry = _receipt_telemetry(dataset_root(directory), receipt)
    image_codes = Counter(
        item.outcome.error_code
        for item in receipt.items
        if item.state == "FAILED"
        and item.outcome is not None
        and item.outcome.error_code in _IMAGE_CODES
    )
    codes = {code: count for code, count in image_codes.items() if code is not None}
    notes = [_TELEMETRY_NOTES[telemetry.status]]
    if receipt.state == "UNCONFIRMED":
        notes.append(
            "No terminal execution receipt was available. Unknown work may have run."
        )
        if not controller_exited:
            notes.append("The controller may still be running or may have stopped.")
    if controller_exited:
        notes.append("Controller termination was reported by the operator.")
    if telemetry.observed_worker_exits:
        notes.append(_EXIT_NOTE)
    error = _safe_code(receipt.error_code)
    work = _work(receipt.counts)
    return DiagnosticSummary(
        source="local_receipt",
        state=receipt.state,
        requested_workers=receipt.workers,
        cancel_requested=receipt.cancel_requested,
        controller_exit="reported_by_operator"
        if controller_exited
        else "not_established",
        work=work,
        error_code=error,
        image_error_codes=codes,
        failure_kinds=_failure_kinds(error, work["failed"], codes),
        telemetry=telemetry,
        notes=notes,
    )


def _event_exits(
    snapshot: LiveSnapshot,
) -> Iterable[tuple[Scope, str, dict[str, object]]]:
    """Yield retained exit observations suitable for deduplication within their
    execution scopes.

    Args:
        snapshot: Point-in-time observation or retained snapshot being checked.

    Yields:
        Scope, execution owner, and retained exit observation.
    """
    for event in snapshot.events:
        owner = event.get("execution_id")
        if event["type"] != "worker_exited" or not isinstance(owner, str):
            continue
        scope: Scope = (
            "execution" if event.get("trial_index") is None else "calibration"
        )
        yield scope, owner, event

    pool = snapshot.pool
    if pool is None:
        return
    scope = "calibration" if pool.trial is not None else "execution"
    for worker in pool.observed_workers:
        yield scope, pool.execution_id, worker


def diagnose_snapshot(snapshot: LiveSnapshot) -> DiagnosticSummary:
    """Project a current full retained suffix and latest pool into shareable evidence.

    Args:
        snapshot: Point-in-time observation or retained snapshot being checked.

    Returns:
        Shareable failure and coverage evidence.
    """
    status: TelemetryStatus = "best_effort"
    if snapshot.pool is None:
        status = "not_started"
    elif snapshot.coverage == "unavailable":
        status = "unavailable"
    elif snapshot.coverage == "best_effort_with_gaps":
        status = "incomplete"
    telemetry = TelemetryEvidence(
        status=status,
        event_window_evictions=snapshot.event_window_evictions,
        transport_dropped_lower_bound=snapshot.transport_dropped_lower_bound,
        transport_loss_count_unquantified=snapshot.transport_loss_count_unquantified,
        transport_unavailable=snapshot.transport_unavailable,
        observed_worker_exits=_observed_exits(_event_exits(snapshot)),
    )
    work = _work(snapshot.progress, snapshot.progress["pending"])
    error = _safe_code(snapshot.error_code)
    notes = [
        "Work counts cover final processing. Worker exits can include retained calibration observations.",
        _TELEMETRY_NOTES[telemetry.status],
    ]
    if snapshot.state == "UNCONFIRMED":
        notes.append(
            "A terminal outcome could not be confirmed. Controller termination is unestablished."
        )
    if work["failed"]:
        notes.append(
            "Local execution receipts can provide acknowledged per-image error codes."
        )
    if telemetry.observed_worker_exits:
        notes.append(_EXIT_NOTE)
    return DiagnosticSummary(
        source="live_snapshot",
        operation=snapshot.operation,
        state=snapshot.state,
        requested_workers=(
            snapshot.pool.requested_workers
            if snapshot.pool is not None and snapshot.pool.trial is None
            else snapshot.requested_workers
        ),
        cancel_requested=snapshot.cancel_requested,
        controller_exit="not_established",
        work=work,
        error_code=error,
        image_error_codes=None,
        failure_kinds=_failure_kinds(error, work["failed"]),
        telemetry=telemetry,
        notes=notes,
    )
