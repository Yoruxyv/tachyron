# Copyright (c) 2026 Hans Valerie
"""Fixed-run telemetry evidence, transport failure and real spawn coverage."""

import json
import multiprocessing
import os
from collections.abc import Iterable
from pathlib import Path
from threading import Thread
from time import monotonic, sleep
from typing import NoReturn
from unittest.mock import Mock

import pytest

from tachyron.execution import inspect_execution, run_local, runner
from tachyron.execution.diagnostics import ObservedExit, diagnose_execution
from tachyron.execution.storage import _array, _object
from tachyron.execution.telemetry_storage import inspect_telemetry
from tachyron.processing import (
    ImageOutcome,
    ManifestEntry,
    ProcessingError,
    ResourceLimits,
    TransformConfig,
    process_image,
)
from tachyron.workers import WorkerExecutionError, operational
from tachyron.workers import telemetry as worker_telemetry
from tachyron.workers.telemetry import WorkerTelemetry, _Worker
from tests.benchmark_helpers import make_manifest
from tests.test_workers import exit_in_worker

_CONFIG = TransformConfig(2, 2)


def _events(snapshot: dict[str, object]) -> list[dict[str, object]]:
    """Provide events behavior for the test.

    Args:
        snapshot: Point-in-time observation or retained snapshot being checked.
    """
    return [_object(event) for event in _array(snapshot["recent_events"])]


def _kinds(snapshot: dict[str, object]) -> list[object]:
    """Provide kinds behavior for the test.

    Args:
        snapshot: Point-in-time observation or retained snapshot being checked.
    """
    return [event["type"] for event in _events(snapshot)]


def _assert_child_observations(
    snapshot: dict[str, object], expected: set[str], observed: Iterable[object]
) -> None:
    """Allow missing child observations only when the collector reports a gap."""
    missing = expected.difference(observed)
    assert not missing or snapshot["coverage"] == "best_effort_with_gaps", (
        f"Missing child observations without a reported coverage gap: {sorted(missing)}"
    )


def coordinated_image(
    root: Path,
    entry: ManifestEntry,
    output: Path,
    config: TransformConfig,
    limits: ResourceLimits,
) -> ImageOutcome:
    """Require two actual child participants without relying on scheduling speed.

    Args:
        root: Root directory containing the applicable input or owned files.
        entry: Manifest item identifying the input bytes and relative path.
        output: Destination under the caller's output namespace.
        config: Fixed image transformation and dimensions.
        limits: Resource policy applied to the workload.

    Returns:
        One image result, with either a published output or a safe error code.

    Raises:
        RuntimeError: Only one child participated.
    """
    (output / f"participant-{os.getpid()}").touch()
    deadline = monotonic() + 15
    while len(list(output.glob("participant-*"))) < 2:
        if monotonic() >= deadline:
            raise RuntimeError("Only one child participated")
        sleep(0.01)
    return process_image(root, entry, output, config, limits)


def abrupt_exit(
    root: Path,
    entry: ManifestEntry,
    output: Path,
    config: TransformConfig,
    limits: ResourceLimits,
) -> NoReturn:
    """Terminate the process, rather than reporting an exception via a future.

    Args:
        root: Root directory containing the applicable input or owned files.
        entry: Manifest item identifying the input bytes and relative path.
        output: Destination under the caller's output namespace.
        config: Fixed image transformation and dimensions.
        limits: Resource policy applied to the workload.
    """
    os._exit(23)


def exit_holding_telemetry_lock(
    root: Path,
    entry: ManifestEntry,
    output: Path,
    config: TransformConfig,
    limits: ResourceLimits,
) -> NoReturn:
    """Leave a process-shared lock owned by a killed child.

    Args:
        root: Root directory containing the applicable input or owned files.
        entry: Manifest item identifying the input bytes and relative path.
        output: Destination under the caller's output namespace.
        config: Fixed image transformation and dimensions.
        limits: Resource policy applied to the workload.
    """
    channel = worker_telemetry._child.channel
    assert channel is not None
    assert channel.lock.acquire(timeout=5)
    os._exit(24)


def test_bounded_history_and_transport_loss_are_not_accounting() -> None:
    """Check bounded history and transport loss are not accounting."""
    collector = WorkerTelemetry("run", "digest", 8, window=3, queue_capacity=1)
    worker = _Worker(bytes(16), 1234, 12.5)
    collector.channel.send("task_started", worker, 10, index=0)
    collector.channel.send("task_started", worker, 11, index=1)
    collector.drain()
    for index in range(10_000):
        collector.task("task_submitted", index)
    collector.request_cancel()
    counts = {"succeeded": 0, "failed": 0, "unknown": 1, "not_started": 9999}
    snapshot = collector.terminal_snapshot(
        "CANCELLED", counts, cancel_requested=True, error_code=None
    )
    assert snapshot["snapshot_sequence"] == 10_004
    assert snapshot["event_window_evictions"] == 10_001
    assert snapshot["dropped_event_count_lower_bound"] == 10_002
    assert snapshot["transport_dropped_lower_bound"] == 1
    assert snapshot["coverage"] == "best_effort_with_gaps"
    assert snapshot["counts"] == counts
    assert _kinds(snapshot) == [
        "task_submitted",
        "cancel_requested",
        "execution_terminal",
    ]


def test_busy_transport_skips_observation_and_recovers_after_unlock() -> None:
    """Check busy transport skips observation and recovers after unlock."""
    collector = WorkerTelemetry("run", "digest", 1)
    channel = collector.channel
    worker = _Worker(bytes(16), 1234, None)

    def send_during_contention() -> None:
        channel.send("worker_started", worker, 10)
        channel.send("task_started", worker, 11, index=0)

    sender = Thread(target=send_during_contention, daemon=True)
    with channel.lock:
        sender.start()
        sender.join(timeout=5)
        returned_while_locked = not sender.is_alive()
    sender.join(timeout=5)
    assert returned_while_locked
    channel.send("worker_ready", worker, 12)
    channel.send("task_started", worker, 13, index=1)
    collector.drain()
    counts = {"succeeded": 2, "failed": 0, "unknown": 0, "not_started": 0}
    snapshot = collector.terminal_snapshot(
        "COMPLETED", counts, cancel_requested=False, error_code=None
    )
    assert snapshot["counts"] == counts
    assert snapshot["coverage"] == "best_effort_with_gaps"
    assert snapshot["transport_loss_count_unquantified"] is True
    assert snapshot["transport_dropped_lower_bound"] == 0
    assert snapshot["event_window_evictions"] == 0
    assert _kinds(snapshot) == [
        "execution_started",
        "worker_ready",
        "task_started",
        "execution_terminal",
    ]
    _assert_child_observations(
        snapshot, {"worker_started", "worker_ready"}, _kinds(snapshot)
    )
    assert [
        event["index"] for event in _events(snapshot) if event["type"] == "task_started"
    ] == [1]


@pytest.mark.parametrize("missing", worker_telemetry.CHILD_EVENTS)
def test_missing_child_observation_without_reported_gap_is_detected(
    missing: str,
) -> None:
    """Simulate one unexplained omission with an otherwise healthy channel."""
    collector = WorkerTelemetry("run", "digest", 1)
    worker = _Worker(bytes(16), 1234, None)
    for observed_at, kind in enumerate(worker_telemetry.CHILD_EVENTS, start=1):
        if kind != missing:
            collector.channel.send(kind, worker, observed_at, index=0)
    collector.drain()
    snapshot = collector.terminal_snapshot(
        "COMPLETED", {"succeeded": 1}, cancel_requested=False, error_code=None
    )
    assert snapshot["coverage"] == "best_effort_unverified_delivery"

    with pytest.raises(AssertionError, match=missing):
        _assert_child_observations(
            snapshot, set(worker_telemetry.CHILD_EVENTS), _kinds(snapshot)
        )


def test_child_signal_does_not_assume_submission_or_success() -> None:
    """Check child signal does not assume submission or success."""
    collector = WorkerTelemetry("run", "digest", 2)
    collector.channel.send("task_started", _Worker(bytes(16), 1234, None), 10, index=1)
    collector.drain()
    snapshot = collector.terminal_snapshot(
        "FAILED",
        {"succeeded": 0, "failed": 0, "unknown": 1, "not_started": 0},
        cancel_requested=False,
        error_code="worker_failure",
    )
    assert _kinds(snapshot) == [
        "execution_started",
        "task_started",
        "execution_terminal",
    ]
    start = _events(snapshot)[1]
    assert start["origin"] == "child"
    assert start["worker_monotonic_ns"] == 10
    assert start["attempt_id"] == "run:1"
    assert len(_array(snapshot["observed_workers"])) == 1


def test_cancelled_before_start_never_creates_worker(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Check cancelled before start never creates worker.

    Args:
        tmp_path: Pytest-managed temporary workspace for the case.
        monkeypatch: Scoped fixture that restores changes after the test.
    """
    manifest = make_manifest(tmp_path / "inputs")
    output = tmp_path / "output"
    factory = Mock(side_effect=AssertionError("pool must never start"))
    monkeypatch.setattr(operational, "ProcessPoolExecutor", factory)
    result = run_local(
        manifest.root, output, _CONFIG, 8, cancelled=lambda: True, telemetry=True
    )
    factory.assert_not_called()
    assert result.state == "CANCELLED"
    snapshot = inspect_telemetry(output)
    assert snapshot["observed_workers"] == []
    assert snapshot["requested_worker_cap"] == 8
    assert _object(snapshot["counts"])["not_started"] == len(manifest.entries)
    assert _kinds(snapshot) == [
        "execution_started",
        "cancel_requested",
        "execution_terminal",
    ]


@pytest.mark.spawn
def test_real_worker_attempts_and_telemetry_off_compatibility(tmp_path: Path) -> None:
    """Check real worker attempts and telemetry off compatibility.

    Args:
        tmp_path: Pytest-managed temporary workspace for the case.
    """
    manifest = make_manifest(tmp_path / "inputs")
    before = {p.pid for p in multiprocessing.active_children()}
    output = tmp_path / "output"
    off_output = tmp_path / "off"
    result = run_local(manifest.root, output, _CONFIG, 1, telemetry=True)
    off = run_local(manifest.root, off_output, _CONFIG, 1)
    assert result.state == off.state == "COMPLETED"
    assert result.items == off.items
    assert len(result.items) == result.counts["succeeded"] == len(manifest.entries)
    assert inspect_execution(output) == result
    assert inspect_execution(off_output) == off
    assert not (off_output / "telemetry.json").exists()
    with pytest.raises(ProcessingError, match="Operational telemetry unavailable"):
        inspect_telemetry(off_output)
    snapshot = inspect_telemetry(output)
    assert snapshot["run_id"] == result.execution_id
    assert snapshot["manifest_sha256"] == result.manifest_sha256
    assert snapshot["counts"] == result.counts
    (worker,) = [_object(row) for row in _array(snapshot["observed_workers"])]
    assert worker["state"] == "EXITED"
    assert worker["exit_code"] == 0
    assert worker["pid"] != os.getpid()
    observations = _events(snapshot)
    (exited,) = [event for event in observations if event["type"] == "worker_exited"]
    assert exited["origin"] == "parent"
    assert exited["instance_id"] == worker["instance_id"]
    assert exited["pid"] == worker["pid"]
    assert exited["exit_code"] == worker["exit_code"]
    _assert_child_observations(
        snapshot,
        {"worker_started", "worker_ready"},
        (event["type"] for event in observations),
    )
    for event in observations:
        if event["type"] in worker_telemetry.CHILD_EVENTS:
            assert event["origin"] == "child"
            assert event["instance_id"] == worker["instance_id"]
            assert event["pid"] == worker["pid"]
    for index, item in enumerate(result.items):
        assert item.outcome is not None
        name = item.outcome.output_name
        assert name is not None
        assert (output / name).read_bytes() == (off_output / name).read_bytes()
        events = [event for event in observations if event.get("index") == index]
        assert {event["attempt_id"] for event in events} == {
            f"{result.execution_id}:{index}"
        }
        assert events[0]["type"] == "task_submitted"
        end = next(event for event in events if event["type"] == "task_succeeded")
        assert end["instance_id"] == worker["instance_id"]
        _assert_child_observations(
            snapshot, {"task_started"}, (event["type"] for event in events)
        )
    assert {p.pid for p in multiprocessing.active_children()} <= before


@pytest.mark.spawn
def test_multiple_real_workers_and_per_image_failure(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Check multiple real workers and per image failure.

    Args:
        tmp_path: Pytest-managed temporary workspace for the case.
        monkeypatch: Scoped fixture that restores changes after the test.
    """
    manifest = make_manifest(tmp_path / "inputs", corrupt=True)
    output = tmp_path / "output"
    monkeypatch.setattr(operational, "process_image", coordinated_image)
    result = run_local(manifest.root, output, _CONFIG, 2, telemetry=True)
    snapshot = inspect_telemetry(output)
    assert result.state == "FAILED"
    assert result.error_code == "image_failure"
    assert snapshot["counts"] == result.counts
    summary = diagnose_execution(output)
    assert summary.error_code == "image_failure"
    assert set(summary.failure_kinds) == {"image_failure", "input_error"}
    assert summary.image_error_codes == {"invalid_image": 1}
    assert summary.work["acknowledged"] == len(result.items)
    assert summary.telemetry.observed_worker_exits == [ObservedExit("execution", 0, 2)]
    workers = [_object(row) for row in _array(snapshot["observed_workers"])]
    assert len(workers) == 2
    assert len({worker["pid"] for worker in workers}) == 2
    assert len({worker["instance_id"] for worker in workers}) == 2
    assert all(worker["exit_code"] == 0 for worker in workers)
    assert {"task_failed", "task_succeeded"} <= set(_kinds(snapshot))
    attributed = {
        event["instance_id"]
        for event in _events(snapshot)
        if event["type"] in ("task_failed", "task_succeeded")
    }
    assert attributed == {worker["instance_id"] for worker in workers}

    event = next(
        event for event in _events(snapshot) if event["type"] == "task_succeeded"
    )
    other = next(
        worker for worker in workers if worker["instance_id"] != event["instance_id"]
    )
    event.update(
        {field: other[field] for field in ("instance_id", "pid", "birth_time")}
    )
    (output / "telemetry.json").write_text(json.dumps(snapshot), encoding="utf-8")
    with pytest.raises(ProcessingError, match="Operational telemetry unavailable"):
        inspect_telemetry(output)


@pytest.mark.spawn
@pytest.mark.parametrize(
    ("operation", "exit_code", "transport_lost"),
    [
        (exit_in_worker, 0, False),
        (abrupt_exit, 23, False),
        (exit_holding_telemetry_lock, 24, True),
    ],
)
def test_abrupt_and_exception_failures_keep_unknown_tasks(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    operation: object,
    exit_code: int,
    transport_lost: bool,
) -> None:
    """Check abrupt and exception failures keep unknown tasks.

    Args:
        tmp_path: Pytest-managed temporary workspace for the case.
        monkeypatch: Scoped fixture that restores changes after the test.
        operation: Operation receipt or image callable supplied by the owner.
        exit_code: Exit code supplied by the current test fixture.
        transport_lost: Whether to exercise the transport lost case.
    """
    manifest = make_manifest(tmp_path / "inputs")
    output = tmp_path / "output"
    before = {p.pid for p in multiprocessing.active_children()}
    monkeypatch.setattr(operational, "process_image", operation)
    result = run_local(manifest.root, output, _CONFIG, 1, telemetry=True)
    snapshot = inspect_telemetry(output)
    assert result.state == "FAILED"
    assert result.error_code == "worker_failure"
    assert result.counts["unknown"] > 0
    assert result.counts["succeeded"] == result.counts["failed"] == 0
    assert snapshot["counts"] == result.counts
    if transport_lost:
        assert snapshot["transport_loss_count_unquantified"] is True
        assert snapshot["coverage"] == "best_effort_with_gaps"
    assert "task_succeeded" not in _kinds(snapshot)
    assert "task_failed" not in _kinds(snapshot)
    unknown = [event for event in _events(snapshot) if event["type"] == "task_unknown"]
    submitted = {
        event["attempt_id"]
        for event in _events(snapshot)
        if event["type"] == "task_submitted"
    }
    assert {event["attempt_id"] for event in unknown} <= submitted
    assert len(unknown) == result.counts["unknown"]
    assert all("instance_id" not in event for event in unknown)
    (worker_exit,) = [
        event for event in _events(snapshot) if event["type"] == "worker_exited"
    ]
    assert worker_exit["exit_code"] == exit_code
    assert "attempt_id" not in worker_exit
    summary = diagnose_execution(output)
    assert summary.failure_kinds == ["worker_failure"]
    assert summary.work["acknowledged"] == 0
    assert summary.work["unknown"] == result.counts["unknown"]
    assert summary.telemetry.observed_worker_exits == [
        ObservedExit("execution", exit_code, 1)
    ]
    if transport_lost:
        assert summary.telemetry.status == "incomplete"
        assert summary.telemetry.transport_loss_count_unquantified is True
    assert {p.pid for p in multiprocessing.active_children()} <= before


@pytest.mark.spawn
def test_artifact_validation_rejects_malformed_and_misattributed_events(
    tmp_path: Path,
) -> None:
    """Check artifact validation rejects malformed and misattributed events.

    Args:
        tmp_path: Pytest-managed temporary workspace for the case.
    """
    manifest = make_manifest(tmp_path / "inputs")
    output = tmp_path / "output"
    run_local(manifest.root, output, _CONFIG, 1, telemetry=True)
    target = output / "telemetry.json"
    original = target.read_text(encoding="utf-8")
    mutations: tuple[tuple[str, object], ...] = (
        ("run_id", "different-run"),
        ("cancel_requested", True),
        ("snapshot_sequence", 0),
        ("recent_events", ()),
        ("dropped_event_count_lower_bound", 100),
        ("observed_workers", (None,)),
    )
    for key, value in mutations:
        snapshot = _object(json.loads(original))
        snapshot[key] = value
        target.write_text(json.dumps(snapshot), encoding="utf-8")
        with pytest.raises(ProcessingError, match="Operational telemetry unavailable"):
            inspect_telemetry(output)
    for kind, key, value in (
        ("task_succeeded", "attempt_id", "wrong-attempt"),
        ("task_succeeded", "index", True),
        ("task_succeeded", "path", "/private/file"),
        ("worker_exited", "pid", True),
        ("worker_exited", "exit_code", 9),
        ("execution_terminal", "run_state", "FAILED"),
        ("execution_terminal", "error_code", "worker_failure"),
    ):
        snapshot = _object(json.loads(original))
        event = next(row for row in _events(snapshot) if row["type"] == kind)
        event[key] = value
        target.write_text(json.dumps(snapshot), encoding="utf-8")
        with pytest.raises(ProcessingError, match="Operational telemetry unavailable"):
            inspect_telemetry(output)


def test_telemetry_initialization_failure_preserves_receipt(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Check telemetry initialization failure preserves receipt.

    Args:
        tmp_path: Pytest-managed temporary workspace for the case.
        monkeypatch: Scoped fixture that restores changes after the test.
        caplog: Pytest capture fixture for log assertions.
    """
    manifest = make_manifest(tmp_path / "inputs")
    output = tmp_path / "output"
    monkeypatch.setattr(
        runner, "WorkerTelemetry", Mock(side_effect=OSError("private detail"))
    )
    result = run_local(
        manifest.root, output, _CONFIG, 1, telemetry=True, cancelled=lambda: True
    )
    assert inspect_execution(output) == result
    assert result.state == "CANCELLED"
    assert not (output / "telemetry.json").exists()
    assert "could not be initialized" in caplog.text
    assert "private detail" not in caplog.text


def test_telemetry_publication_failure_does_not_change_terminal_receipt(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Check telemetry publication failure does not change terminal receipt.

    Args:
        tmp_path: Pytest-managed temporary workspace for the case.
        monkeypatch: Scoped fixture that restores changes after the test.
        caplog: Pytest capture fixture for log assertions.
    """
    manifest = make_manifest(tmp_path / "inputs")
    output = tmp_path / "output"
    publish = runner.publish_bytes

    def reject_telemetry(directory: Path, name: str, data: bytes) -> None:
        """Inject the reject telemetry scenario at this boundary.

        Args:
            directory: Run or receipt directory associated with this operation.
            name: Filename or key used at this boundary.
            data: Bytes or decoded fields being consumed at this boundary.

        Raises:
            OSError: private detail.
        """
        if name == "telemetry.json":
            raise OSError("private detail")
        publish(directory, name, data)

    monkeypatch.setattr(runner, "publish_bytes", reject_telemetry)
    result = run_local(
        manifest.root, output, _CONFIG, 1, telemetry=True, cancelled=lambda: True
    )
    assert inspect_execution(output) == result
    assert result.state == "CANCELLED"
    assert not (output / "telemetry.json").exists()
    assert "could not be published" in caplog.text
    assert "private detail" not in caplog.text


@pytest.mark.spawn
def test_cancellation_after_dispatch_preserves_observed_worker_outcomes(
    tmp_path: Path,
) -> None:
    """Check cancellation after dispatch preserves observed worker outcomes.

    Args:
        tmp_path: Pytest-managed temporary workspace for the case.
    """
    manifest = make_manifest(tmp_path / "inputs")
    content = (manifest.root / manifest.entries[0].relative_path).read_bytes()
    for index in range(10):
        (manifest.root / f"extra-{index}.png").write_bytes(content)
    output = tmp_path / "output"
    result = run_local(
        manifest.root,
        output,
        _CONFIG,
        1,
        telemetry=True,
        cancelled=(output / "records" / "00000.json").exists,
    )
    snapshot = inspect_telemetry(output)
    assert result.state == "CANCELLED"
    assert result.counts["succeeded"] >= 1
    assert result.counts["not_started"] > 0
    assert result.counts["unknown"] == 0
    assert snapshot["counts"] == result.counts
    assert _kinds(snapshot).count("cancel_requested") == 1
    assert _kinds(snapshot)[-1] == "execution_terminal"


@pytest.mark.spawn
def test_receipt_failure_records_return_without_acknowledgement(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Check receipt failure records return without acknowledgement.

    Args:
        tmp_path: Pytest-managed temporary workspace for the case.
        monkeypatch: Scoped fixture that restores changes after the test.
    """
    manifest = make_manifest(tmp_path / "inputs")
    output = tmp_path / "output"
    publish = Mock(side_effect=OSError("private receipt failure"))
    monkeypatch.setattr(runner, "publish_outcome", publish)
    result = run_local(manifest.root, output, _CONFIG, 1, telemetry=True)
    snapshot = inspect_telemetry(output)
    assert result.error_code == "receipt_failure"
    assert result.counts["succeeded"] >= 1
    assert snapshot["counts"] == result.counts
    assert "task_result_received" in _kinds(snapshot)
    assert "task_succeeded" not in _kinds(snapshot)
    publish.assert_called_once()


@pytest.mark.spawn
def test_unconfirmed_shutdown_cannot_publish_terminal_telemetry(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Check unconfirmed shutdown cannot publish terminal telemetry.

    Args:
        tmp_path: Pytest-managed temporary workspace for the case.
        monkeypatch: Scoped fixture that restores changes after the test.
    """
    manifest = make_manifest(tmp_path / "inputs")
    output = tmp_path / "output"
    shutdown = operational._shutdown_pool

    def lose_confirmation(pool: operational.ProcessPoolExecutor) -> NoReturn:
        """Inject the lose confirmation scenario at this boundary.

        Args:
            pool: Owned process executor for the current batch.

        Raises:
            OSError: lost shutdown confirmation.
        """
        shutdown(pool)
        raise OSError("lost shutdown confirmation")

    monkeypatch.setattr(operational, "_shutdown_pool", lose_confirmation)
    with pytest.raises(WorkerExecutionError, match="shutdown is unconfirmed"):
        run_local(manifest.root, output, _CONFIG, 1, telemetry=True)
    assert inspect_execution(output).state == "UNCONFIRMED"
    assert not (output / "telemetry.json").exists()
