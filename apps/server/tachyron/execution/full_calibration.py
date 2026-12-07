# Copyright (c) 2026 Hans Valerie
"""Versioned, complete-workload comparison for explicitly repeated jobs."""

import hashlib

from tachyron.execution.calibration import Selection, Trial

FULL_MODE = "full-workload-calibration-v1"
FULL_MAX_FILES = 40
FULL_MAX_SECONDS = 120
FULL_PAIRS = 6
FULL_WORKERS = (1, 4)
FULL_METHOD: dict[str, object] = {
    "pairs": FULL_PAIRS,
    "workers": list(FULL_WORKERS),
    "max_files": FULL_MAX_FILES,
    "admission_seconds": FULL_MAX_SECONDS,
    "order": "three-of-each-order-ranked-by-calibration-uuid-v1",
    "endpoint": "fixed-execution-processing-seconds-v1",
    "selection": "every-pair-strictly-over-ten-percent-faster-v1",
}
FULL_STOP_REASONS = frozenset(
    {
        "calibration_disk_budget",
        "calibration_stopped",
        "resources_changed",
        "resource_observations_inadequate",
        "worker_failure",
        "receipt_failure",
        "adaptive_failure",
        "image_failure",
        "fallback_resource_limit",
        "cancelled",
    }
)


def full_schedule(identifier: str) -> tuple[tuple[int, int], ...]:
    """Assign three pairs to each order before any execution is measured."""
    ranked = sorted(
        range(FULL_PAIRS),
        key=lambda pair: hashlib.sha256(f"{identifier}:{pair}".encode()).digest(),
    )
    return tuple(
        (workers, pair)
        for pair in range(FULL_PAIRS)
        for workers in (FULL_WORKERS if pair in ranked[:3] else FULL_WORKERS[::-1])
    )


def usable_full_trial(trial: Trial) -> bool:
    """Check completion, timing and sampled capacity for a linked observation."""
    rss = trial.resources.rss_peak_mib
    budget = trial.memory_budget_mib
    return (
        trial.state == "COMPLETED"
        and trial.error_code is None
        and trial.seconds > 0
        and set(FULL_WORKERS).issubset(trial.feasible_workers)
        and not trial.resources.truncated
        and trial.resources.unavailable_reason is None
        and rss is not None
        and budget is not None
        and rss <= budget
    )


def select_full_workers(
    trials: tuple[Trial, ...], identifier: str, stop: str | None
) -> Selection:
    """Decide once from all six matched pairs, with no extrapolation."""
    schedule = full_schedule(identifier)
    if stop is not None:
        return Selection("INCONCLUSIVE", 1, stop)
    if tuple(
        (trial.workers, trial.repetition) for trial in trials
    ) != schedule or not all(usable_full_trial(trial) for trial in trials):
        return Selection("INCONCLUSIVE", 1, "incomplete_observations")
    for left, right in zip(trials[::2], trials[1::2], strict=True):
        fallback, candidate = sorted((left, right), key=lambda trial: trial.workers)
        if candidate.seconds >= 0.9 * fallback.seconds:
            return Selection("INCONCLUSIVE", 1, "no_clear_execution_gain")
    return Selection("SELECTED", 4, "measured_execution_gain")
