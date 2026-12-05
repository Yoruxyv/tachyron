# Copyright (c) 2026 Hans Valerie
"""Conservative host admission for custom schedules and filter workspace."""

from collections.abc import Callable

from tachyron.benchmarking.models import (
    BenchmarkCapacityError,
    BenchmarkSchedule,
    CustomBenchmarkConfig,
)
from tachyron.execution.resources import has_worker_capacity
from tachyron.processing import DatasetManifest, TransformConfig


def admit_benchmark(
    manifest: DatasetManifest,
    transform: TransformConfig,
    config: BenchmarkSchedule,
    cancelled: Callable[[], bool] | None,
) -> None:
    """Verify workload budgets and current host capacity before any pool starts.

    Args:
        manifest: Frozen benchmark evidence source.
        transform: Shared output configuration.
        config: Canonical custom comparison schedule.
        cancelled: Optional cooperative cancellation predicate.

    Raises:
        BenchmarkError: Work or observed CPU and memory capacity exceed supported bounds.
    """
    if isinstance(config, CustomBenchmarkConfig):
        config.validate_budget(len(manifest.entries), transform)
    elif not transform.extra_working_bytes:
        return
    if not has_worker_capacity(manifest, transform, config.counts, cancelled):
        raise BenchmarkCapacityError(
            "Requested comparison exceeds observed host capacity"
        )
