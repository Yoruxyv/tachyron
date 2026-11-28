# Copyright (c) 2026 Hans Valerie
"""Explicit reuse of a validated adaptive selection through the fixed engine."""

from collections.abc import Callable
from dataclasses import asdict, replace
from pathlib import Path
from typing import Literal

from tachyron.benchmarking.exports import _environment
from tachyron.benchmarking.models import Environment
from tachyron.benchmarking.ownership import experiment_lock
from tachyron.execution.adaptive_storage import _inspect_adaptive, _resources
from tachyron.execution.calibration import ADAPTIVE_MODE
from tachyron.execution.live import LiveTelemetry
from tachyron.execution.models import (
    LOCAL_LIMITS,
    CalibrationReuse,
    ExecutionResult,
    validate_limits,
)
from tachyron.execution.resources import observe_resources
from tachyron.execution.runner import _run_manifest
from tachyron.execution.storage import _array, _integer, _object, _read, _string
from tachyron.processing import (
    DatasetManifest,
    ProcessingError,
    ResourceLimits,
    TransformConfig,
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
        super().__init__(message)
        self.code = code


def _comparable(environment: Environment) -> Environment:
    return replace(
        environment, available_memory_mib=None, git_commit=None, git_dirty=None
    )


def _check_execution_context(
    directory: Path,
    execution_id: object,
    config: TransformConfig,
    environment: Environment,
) -> dict[str, object]:
    admission = _read(directory, "admission.json")
    # Every measured pool must describe the same transform and runtime as the decision.
    observed_environment = _environment(admission["environment"])
    if _comparable(observed_environment) != _comparable(environment):
        raise ValueError("Execution runtime contradicts the calibration")
    if admission["execution_id"] != execution_id or admission["config"] != asdict(
        config
    ):
        raise ValueError("Execution transform or identity contradicts the calibration")
    return admission


def _calibration(
    source: Path,
    manifest: DatasetManifest,
    expected_id: str | None,
) -> CalibrationReuse:
    try:
        source = dataset_root(source)
        (source / "adaptive-admission.json").lstat()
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
        admission, report = _inspect_adaptive(source)
        identifier = _string(report["calibration_id"])
        if expected_id is not None and identifier != expected_id:
            raise ValueError("Calibration identity contradicts its namespace")
        if report["mode"] != ADAPTIVE_MODE:
            raise CalibrationReuseError(
                "calibration_incompatible", "This calibration method is outdated"
            )
        if report["state"] != "COMPLETED":
            raise CalibrationReuseError(
                "calibration_unselected", "Calibration requires a completed source run"
            )
        calibration = _object(report["calibration"])
        selection = _object(calibration["selection"])
        if selection["status"] != "SELECTED":
            raise CalibrationReuseError(
                "calibration_unselected",
                "The source used a fallback without a measured selection",
            )
        if report["manifest_sha256"] != manifest.sha256:
            raise CalibrationReuseError(
                "calibration_incompatible",
                "The dataset differs from the calibrated workload",
            )
        config_data = _object(admission["config"])
        config = TransformConfig(
            _integer(config_data["width"]), _integer(config_data["height"])
        )
        resources = _resources(calibration["resources"])
        previous = resources.environment
        actual = _check_execution_context(
            source / "execution", report["execution_id"], config, previous
        )
        for index, trial in enumerate(_array(calibration["trials"])):
            _check_execution_context(
                source / f"trial-{index:03d}",
                _object(trial)["execution_id"],
                config,
                previous,
            )
        return CalibrationReuse(
            calibration_id=identifier,
            report_sha256=_string(_object(report["timing"])["report_sha256"]),
            execution_id=_string(report["execution_id"]),
            measured_at=_string(actual["created_at"]),
            method=ADAPTIVE_MODE,
            manifest_sha256=manifest.sha256,
            config=config,
            environment=previous,
            workers=_integer(selection["workers"]),
            reason=_string(selection["reason"]),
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
    evidence = _calibration(source, manifest, expected_id)
    # Receipts cannot lower the memory estimate. Every image still passes the
    # active limits in the worker, so use the active worst-case decoded size.
    current = observe_resources(
        evidence.config,
        manifest.limits.max_pixels,
        max(entry.size_bytes for entry in manifest.entries),
    )
    if (
        _comparable(current.environment) != _comparable(evidence.environment)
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
    """Revalidate a local dataset and run the measured fixed policy under one lock."""
    validate_limits(limits)
    with experiment_lock():
        return _run_reused_manifest(
            build_manifest(root, limits),
            output,
            source,
            cancelled=cancelled,
            telemetry=telemetry,
        )
