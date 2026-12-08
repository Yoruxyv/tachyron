# Copyright (c) 2026 Hans Valerie
"""Pure, strict aggregation of complete compatible benchmark evidence."""

import math
import statistics
from dataclasses import dataclass, replace

from tachyron.benchmarking.models import (
    COMPARISON_MODE,
    BenchmarkError,
    CustomBenchmarkConfig,
    Experiment,
    ParityBenchmarkConfig,
    RunRecord,
    Step,
    finite,
    integer,
    make_plan,
    scheduled_counts,
)

_INCONSISTENT_PARITY = "Run has inconsistent output verification evidence"


@dataclass(frozen=True, slots=True)
class Distribution:
    """Sample statistics in the input's units, including undefined cases."""

    count: int
    mean: float | None
    median: float | None
    minimum: float | None
    maximum: float | None
    sample_stddev: float | None


def describe(values: tuple[float, ...]) -> Distribution:
    """Describe finite nonnegative observations; use sample deviation (ddof=1).

    Args:
        values: Finite nonnegative observations in a shared unit.

    Returns:
        Statistics with no sample deviation for fewer than two observations.

    Raises:
        BenchmarkError: Statistics require finite nonnegative observations.
            Statistics exceed representable values.
    """
    if any(not finite(value) for value in values):
        raise BenchmarkError("Statistics require finite nonnegative observations")
    if not values:
        return Distribution(0, None, None, None, None, None)
    result = Distribution(
        len(values),
        statistics.mean(values),
        statistics.median(values),
        min(values),
        max(values),
        statistics.stdev(values) if len(values) > 1 else None,
    )
    if any(
        value is not None and not finite(value)
        for value in (result.mean, result.median, result.sample_stddev)
    ):
        raise BenchmarkError("Statistics exceed representable values")
    return result


def throughput(succeeded: int, seconds: float | None) -> float | None:
    """Return completed images/second, or null for undefined/nonfinite division.

    Args:
        succeeded: Number of successfully processed images in the batch.
        seconds: Elapsed duration in seconds.

    Returns:
        Successful images per second, or None for unavailable or invalid duration.

    Raises:
        BenchmarkError: Successful image count must be a nonnegative integer.
    """
    if not integer(succeeded):
        raise BenchmarkError("Successful image count must be a nonnegative integer")
    if seconds is None or not finite(seconds) or seconds <= 0:
        return None
    value = succeeded / seconds
    return value if math.isfinite(value) else None


@dataclass(frozen=True, slots=True)
class WorkerSummary:
    """Measured statistics, or explicitly unavailable incomplete-comparison fields."""

    workers: int
    measured_count: int
    complete: bool
    elapsed: Distribution | None = None
    mean_throughput: float | None = None
    speedup: float | None = None
    efficiency_percent: float | None = None
    cpu_mean_core_percent: float | None = None
    rss_peak_mib: float | None = None
    cpu_runs_available: int = 0
    memory_runs_available: int = 0


def _validate_image_accounting(record: RunRecord, input_count: int) -> None:
    """Check known workload totals and reject incomplete successful results.

    Args:
        record: Benchmark record associated with the planned step.
        input_count: Number of manifest entries.

    Raises:
        BenchmarkError: Run counts do not account for the fixed workload. A
            successful run must have complete counts and valid timing.
    """
    missing = (
        sum(issue.code == "missing_result" for issue in record.parity.issues)
        if record.parity is not None
        else 0
    )
    if (
        record.succeeded is not None
        and record.failed is not None
        and record.succeeded + record.failed + missing != input_count
    ):
        raise BenchmarkError("Run counts do not account for the fixed workload")
    if record.status != "success":
        return
    if (
        record.succeeded != input_count
        or record.failed != 0
        or record.succeeded is None
        or throughput(record.succeeded, record.elapsed_seconds) is None
    ):
        raise BenchmarkError(
            "A successful run must have complete counts and valid timing"
        )


def _validate_record(
    record: RunRecord, step: Step, context_id: str, input_count: int
) -> None:
    """Check one scheduled attempt's identity, workload result and CPU coverage.

    Args:
        record: Benchmark record associated with the planned step.
        step: Planned configuration, repetition, and execution order.
        context_id: Canonical digest of the experiment's frozen context.
        input_count: Number of inputs in the frozen workload.

    Raises:
        BenchmarkError: Mixed context, duplicate, missing or reordered run records.
            Observed CPU intervals exceed the run's measured duration.
    """
    if record.step != step or record.context_id != context_id:
        raise BenchmarkError(
            "Mixed context, duplicate, missing or reordered run records"
        )
    _validate_image_accounting(record, input_count)
    if record.telemetry.cpu_observed_seconds > 0 and (
        record.elapsed_seconds is None
        or record.telemetry.cpu_observed_seconds > record.elapsed_seconds
    ):
        raise BenchmarkError(
            "Observed CPU intervals exceed the run's measured duration"
        )


def _validate_parity(experiment: Experiment) -> None:
    """Select the parity evidence contract based on the plan and recorded execution
    mode.

    Args:
        experiment: Comparison context, frozen plan, and retained run records.

    Raises:
        BenchmarkError: Output verification policy differs from the schedule.
    """
    enabled = isinstance(experiment.config, ParityBenchmarkConfig)
    if enabled != (experiment.context.execution_mode == COMPARISON_MODE):
        raise BenchmarkError("Output verification policy differs from the schedule")
    if enabled:
        _validate_sequential_parity(experiment.records, experiment.context.input_count)
    elif any(
        record.parity is not None or record.error_code == "output_verification_failure"
        for record in experiment.records
    ):
        raise BenchmarkError(_INCONSISTENT_PARITY)


def _validate_sequential_parity(records: tuple[RunRecord, ...], total: int) -> None:
    """Check v3 coverage and consistency against the sequential reference.

    Args:
        records: Retained run records in schedule order.
        total: Total input images in the workload.

    Raises:
        BenchmarkError: Verification does not account for the frozen workload. Run
            results contradict the sequential pixel reference.
    """
    reference = None
    for index, record in enumerate(records):
        parity = record.parity
        if parity is None:
            if record.status == "success" or record.error_code in (
                "image_failure",
                "cleanup_failure",
            ):
                raise BenchmarkError(_INCONSISTENT_PARITY)
            continue
        if (
            parity.verified + len(parity.issues) != total
            or any(issue.index >= total for issue in parity.issues)
            or record.succeeded is None
            or sum(issue.code == "image_failure" for issue in parity.issues)
            != record.failed
            or (
                index == 0
                and any(issue.code == "pixel_mismatch" for issue in parity.issues)
            )
        ):
            raise BenchmarkError(
                "Verification does not account for the frozen workload"
            )
        if index == 0:
            reference = parity.pixels_sha256
        complete = (
            parity.pixels_sha256 is not None and parity.pixels_sha256 == reference
        )
        if (
            (parity.pixels_sha256 is not None and not complete)
            or (record.status == "success" and not complete)
            or (record.error_code == "output_verification_failure" and complete)
            or (record.error_code == "image_failure") != bool(record.failed)
        ):
            raise BenchmarkError(
                "Run results contradict the sequential pixel reference"
            )


def validate(experiment: Experiment) -> None:
    """Reject mixed provenance, reordered/duplicate records or dishonest accounting.

    Args:
        experiment: Comparison context, frozen plan, and retained run records.

    Raises:
        BenchmarkError: Run plan differs from its declared seeded schedule.
            Configuration differs from the fixed comparison context. More records
            than planned executions. An experiment cannot execute more runs after
            its first failure. Experiment completion status contradicts its
            evidence.
    """
    if experiment.plan != make_plan(experiment.config, experiment.experiment_id):
        raise BenchmarkError("Run plan differs from its declared seeded schedule")
    if (
        experiment.context.tiny != experiment.config.tiny
        or experiment.context.sampling_interval != experiment.config.sampling_interval
    ):
        raise BenchmarkError("Configuration differs from the fixed comparison context")
    if len(experiment.records) > len(experiment.plan):
        raise BenchmarkError("More records than planned executions")
    if any(record.status != "success" for record in experiment.records[:-1]):
        raise BenchmarkError(
            "An experiment cannot execute more runs after its first failure"
        )
    context = experiment.context
    context_id = context.digest
    for record, step in zip(experiment.records, experiment.plan, strict=False):
        _validate_record(record, step, context_id, context.input_count)
    _validate_parity(experiment)
    complete = len(experiment.records) == len(experiment.plan) and all(
        record.status == "success" for record in experiment.records
    )
    if (
        experiment.status not in ("success", "failed", "interrupted")
        or (experiment.status == "success") != complete
    ):
        raise BenchmarkError("Experiment completion status contradicts its evidence")


def _summarize_worker(workers: int, records: tuple[RunRecord, ...]) -> WorkerSummary:
    """Aggregate one configuration's measured runs before baseline comparison.

    Args:
        workers: Requested process count.
        records: Retained run records in schedule order.

    Returns:
        Computed statistics for one worker configuration.
    """
    durations = tuple(
        record.elapsed_seconds
        for record in records
        if record.elapsed_seconds is not None
    )
    elapsed = describe(durations)
    per_run_rates = tuple(
        throughput(record.succeeded, record.elapsed_seconds)
        for record in records
        if record.succeeded is not None
    )
    mean_throughput = statistics.mean(
        rate for rate in per_run_rates if rate is not None
    )
    cpu = tuple(
        record.telemetry
        for record in records
        if record.telemetry.cpu_mean_core_percent is not None
    )
    memory = tuple(
        record.telemetry.rss_peak_mib
        for record in records
        if record.telemetry.rss_peak_mib is not None
    )
    seconds = sum(sample.cpu_observed_seconds for sample in cpu)
    observed_cpu = (
        sum(
            sample.cpu_mean_core_percent * sample.cpu_observed_seconds
            for sample in cpu
            if sample.cpu_mean_core_percent is not None
        )
        / seconds
        if seconds > 0
        else None
    )
    return WorkerSummary(
        workers,
        elapsed.count,
        True,
        elapsed=elapsed,
        mean_throughput=mean_throughput,
        cpu_mean_core_percent=observed_cpu,
        rss_peak_mib=max(memory) if memory else None,
        cpu_runs_available=len(cpu),
        memory_runs_available=len(memory),
    )


def _compare_to_baseline(
    summary: WorkerSummary, baseline: float | None
) -> WorkerSummary:
    """Attach finite ratio-of-means scaling values without rounding intermediates.

    Args:
        summary: Computed metrics for one worker configuration.
        baseline: Complete measured mean duration for the versioned speedup baseline.

    Returns:
        Computed statistics for one worker configuration.

    Raises:
        BenchmarkError: Baseline and selected durations must be positive. Speedup
            exceeds representable values.
    """
    duration = summary.elapsed.mean if summary.elapsed is not None else None
    if baseline is None or duration is None or duration <= 0:
        raise BenchmarkError("Baseline and selected durations must be positive")
    speedup = baseline / duration
    efficiency = speedup / summary.workers * 100 if summary.workers else None
    if not math.isfinite(speedup) or (
        efficiency is not None and not math.isfinite(efficiency)
    ):
        raise BenchmarkError("Speedup exceeds representable values")
    return replace(summary, speedup=speedup, efficiency_percent=efficiency)


def _complete_summaries(
    counts: tuple[int, ...],
    records: tuple[RunRecord, ...],
) -> tuple[WorkerSummary, ...]:
    """Aggregate complete evidence before comparing against the declared baseline.

    Args:
        counts: Known outcome counts from retained evidence.
        records: Retained run records in schedule order.
    """
    summaries = tuple(
        _summarize_worker(
            workers,
            tuple(
                record
                for record in records
                if record.step.workers == workers and not record.step.warmup
            ),
        )
        for workers in counts
    )
    if counts[0] not in (0, 1):
        return summaries
    baseline = summaries[0].elapsed.mean if summaries[0].elapsed is not None else None
    return tuple(_compare_to_baseline(summary, baseline) for summary in summaries)


def _partial_custom(experiment: Experiment) -> tuple[WorkerSummary, ...]:
    """Summarize retained successes per configuration and mark configurations with
    missing repetitions.

    Args:
        experiment: Comparison context, frozen plan, and retained run records.
    """
    summaries: list[WorkerSummary] = []
    for count in scheduled_counts(experiment.config):
        measured = tuple(
            record
            for record in experiment.records
            if record.step.workers == count
            and not record.step.warmup
            and record.status == "success"
        )
        summary = (
            _summarize_worker(count, measured)
            if measured
            else WorkerSummary(count, 0, False)
        )
        summaries.append(
            replace(summary, complete=len(measured) == experiment.config.repetitions)
        )
    return tuple(summaries)


def summarize(
    experiment: Experiment, *, require_complete: bool = True
) -> tuple[WorkerSummary, ...]:
    """Compare measured means against the versioned baseline, excluding warm-ups.

    Args:
        experiment: One fixed-context experiment with raw ordered evidence.
        require_complete: Reject failures, or return clearly incomplete null summaries.

    Returns:
        One worker summary per supported configuration, in numeric worker order.

    Raises:
        BenchmarkError: Invalid provenance/accounting or incomplete comparison.
    """
    validate(experiment)
    if experiment.status == "success":
        return _complete_summaries(
            scheduled_counts(experiment.config), experiment.records
        )
    if require_complete:
        raise BenchmarkError("An unsuccessful experiment is not a complete comparison")
    if isinstance(experiment.config, CustomBenchmarkConfig):
        return _partial_custom(experiment)
    return tuple(
        WorkerSummary(
            workers,
            sum(
                not record.step.warmup and record.step.workers == workers
                for record in experiment.records
            ),
            False,
        )
        for workers in experiment.config.counts
    )
