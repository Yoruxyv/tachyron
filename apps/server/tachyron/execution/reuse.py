# Copyright (c) 2026 Hans Valerie
"""Explicit reuse of a validated adaptive selection through the fixed engine."""

from collections.abc import Callable
from pathlib import Path
from typing import Literal

from tachyron.benchmarking.ownership import experiment_lock
from tachyron.execution.adaptive_storage import (
    ADAPTIVE_ADMISSION_FILENAME,
    calibration_runtime,
    read_adaptive_receipt,
    verify_reuse_links,
)
from tachyron.execution.calibration import ADAPTIVE_MODE
from tachyron.execution.full_calibration import FULL_MODE
from tachyron.execution.live import LiveTelemetry
from tachyron.execution.models import (
    LOCAL_LIMITS,
    CalibrationReuse,
    ExecutionResult,
    validate_limits,
)
from tachyron.execution.resources import observe_resources
from tachyron.execution.runner import _run_manifest
from tachyron.processing import (
    DatasetManifest,
    ProcessingError,
    ResourceLimits,
    build_manifest,
)
from tachyron.processing.dataset import dataset_root

CalibrationErrorCode = Literal[
    "calibration_unavailable",
    "calibration_invalid",
    "calibration_unselected",
    "calibration_incompatible",
    "calibration_capacity",
]


class CalibrationReuseError(ValueError):
    """An explicit reuse request cannot safely use the referenced evidence."""

    def __init__(self, code: CalibrationErrorCode, message: str) -> None:
        """Initialize a public calibration error with its stable classification and safe
        message.

        Args:
            code: Machine-readable classification exposed by this result.
            message: Public diagnostic text for the error.
        """
        super().__init__(message)
        self.code = code


def _load_reusable_calibration(
    source: Path,
    manifest: DatasetManifest,
    expected_id: str | None,
) -> CalibrationReuse:
    """Validate a completed adaptive report and its linked execution evidence for
    reuse.

    Args:
        source: Directory containing the source calibration and its linked receipts.
        manifest: Frozen ordered input entries and their resource limits.
        expected_id: Required owner identifier, when supplied.

    Returns:
        Validated choice and provenance linking the source calibration.

    Raises:
        CalibrationReuseError: No adaptive receipt is available for this source. The
            adaptive receipt source cannot be read safely. The adaptive receipt or
            its linked execution evidence is invalid.
    """
    try:
        source = dataset_root(source)
        (source / ADAPTIVE_ADMISSION_FILENAME).lstat()
    except FileNotFoundError as error:
        raise CalibrationReuseError(
            "calibration_unavailable",
            "No adaptive receipt is available for this source",
        ) from error
    except (OSError, ProcessingError) as error:
        raise CalibrationReuseError(
            "calibration_invalid", "The adaptive receipt source cannot be read safely"
        ) from error

    try:
        receipt = read_adaptive_receipt(source)
        if expected_id is not None and receipt.calibration_id != expected_id:
            raise ValueError("Calibration identity contradicts its namespace")
        if receipt.mode not in {ADAPTIVE_MODE, FULL_MODE}:
            raise CalibrationReuseError(
                "calibration_incompatible", "This calibration method is outdated"
            )
        if not receipt.completed:
            raise CalibrationReuseError(
                "calibration_unselected", "Calibration requires a completed source run"
            )
        calibration = receipt.calibration
        execution_id = receipt.execution_id
        report_sha256 = receipt.report_sha256
        if calibration is None or execution_id is None or report_sha256 is None:
            raise ValueError("Completed calibration is missing validated evidence")
        selection = calibration.selection
        if selection.status != "SELECTED":
            raise CalibrationReuseError(
                "calibration_unselected",
                "The source used a fallback without a measured selection",
            )
        if receipt.manifest_sha256 != manifest.sha256:
            raise CalibrationReuseError(
                "calibration_incompatible",
                "The dataset differs from the calibrated workload",
            )
        measured_at = verify_reuse_links(
            source, execution_id, receipt.config, calibration
        )
        resources = calibration.resources
        return CalibrationReuse(
            calibration_id=receipt.calibration_id,
            report_sha256=report_sha256,
            execution_id=execution_id,
            measured_at=measured_at,
            method=receipt.mode,
            manifest_sha256=manifest.sha256,
            config=receipt.config,
            environment=resources.environment,
            workers=selection.workers,
            reason=selection.reason,
            cpu_quota_cores=resources.cpu_quota_cores,
            constraint_status=resources.constraint_status,
        )
    except CalibrationReuseError:
        raise
    except (OSError, ValueError, KeyError, TypeError, RecursionError) as error:
        raise CalibrationReuseError(
            "calibration_invalid",
            "The adaptive receipt or its linked execution evidence is invalid",
        ) from error


def _run_reused_manifest(
    manifest: DatasetManifest,
    output: Path,
    source: Path,
    *,
    expected_id: str | None = None,
    cancelled: Callable[[], bool] | None = None,
    telemetry: bool = False,
    live: LiveTelemetry | None = None,
) -> ExecutionResult:
    """Recheck runtime identity and worker feasibility before applying the recorded
    selection.

    Args:
        manifest: Frozen ordered input entries and their resource limits.
        output: Destination under the caller's output namespace.
        source: Directory containing the source calibration and its linked receipts.
        expected_id: Required owner identifier, when supplied.
        cancelled: Cooperative stop callback. A true result requests cancellation.
        telemetry: Whether to retain observation evidence for this execution.
        live: Optional live telemetry owner for the active operation.

    Returns:
        Known outcomes in manifest order and the observed execution state.

    Raises:
        CalibrationReuseError: The calibrated machine or runtime has changed. The
            selected worker count is no longer feasible.
    """
    evidence = _load_reusable_calibration(source, manifest, expected_id)
    # Receipts cannot lower the memory estimate. Every image still passes the
    # active limits in the worker, so use the active worst-case decoded size.
    current = observe_resources(
        evidence.config,
        manifest.limits.max_pixels,
        max(entry.size_bytes for entry in manifest.entries),
    )
    if (
        calibration_runtime(current.environment)
        != calibration_runtime(evidence.environment)
        or current.constraint_status != evidence.constraint_status
        or current.cpu_quota_cores != evidence.cpu_quota_cores
    ):
        raise CalibrationReuseError(
            "calibration_incompatible", "The calibrated machine or runtime has changed"
        )
    if evidence.workers not in current.candidates:
        raise CalibrationReuseError(
            "calibration_capacity", "The selected worker count is no longer feasible"
        )
    return _run_manifest(
        manifest,
        output,
        evidence.config,
        evidence.workers,
        cancelled=cancelled,
        telemetry=telemetry,
        live=live,
        calibration_reuse=evidence,
    )


def run_reusing_calibration(
    root: Path,
    output: Path,
    source: Path,
    *,
    limits: ResourceLimits = LOCAL_LIMITS,
    cancelled: Callable[[], bool] | None = None,
    telemetry: bool = False,
) -> ExecutionResult:
    """Revalidate a local dataset and run the measured fixed policy under one lock.

    Args:
        root: Root directory containing the applicable input or owned files.
        output: Destination under the caller's output namespace.
        source: Directory containing the source calibration and its linked receipts.
        limits: Resource policy applied to the workload.
        cancelled: Cooperative stop callback. A true result requests cancellation.
        telemetry: Whether to retain observation evidence for this execution.

    Returns:
        Known outcomes in manifest order and the observed execution state.
    """
    validate_limits(limits)
    with experiment_lock():
        return _run_reused_manifest(
            build_manifest(root, limits),
            output,
            source,
            cancelled=cancelled,
            telemetry=telemetry,
        )
