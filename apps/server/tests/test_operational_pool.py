# Copyright (c) 2026 Hans Valerie
"""Controlled scheduling boundaries; real spawn is covered by local execution tests."""

from collections.abc import Callable, Iterable
from concurrent.futures import Future
from concurrent.futures.process import BrokenProcessPool
from pathlib import Path
from threading import Event
from typing import Literal
from unittest.mock import Mock

import pytest

from tachyron.execution import inspect_execution, run_local, runner
from tachyron.processing import (
    ImageOutcome,
    ManifestEntry,
    ResourceLimits,
    TransformConfig,
)
from tachyron.workers import WorkerExecutionError, operational
from tests.benchmark_helpers import make_manifest


class ControlledPool:
    """Model two dispatched calls and a cancellable pending window without sleeps."""

    def __init__(self) -> None:
        """Initialize the state owned by the test double."""
        self._processes: dict[int, object] = {}
        self._executor_manager_thread = None
        self.calls: dict[Future[ImageOutcome], Callable[[], ImageOutcome]] = {}
        self.closed = False
        self.peak = 0

    def submit(
        self,
        function: Callable[
            [Path, ManifestEntry, Path, TransformConfig, ResourceLimits], ImageOutcome
        ],
        root: Path,
        entry: ManifestEntry,
        output: Path,
        config: TransformConfig,
        limits: ResourceLimits,
    ) -> Future[ImageOutcome]:
        """Provide submit behavior for the test.

        Args:
            function: Callable used for function in this operation.
            root: Root directory containing the applicable input or owned files.
            entry: Manifest item identifying the input bytes and relative path.
            output: Destination under the caller's output namespace.
            config: Fixed image transformation and dimensions.
            limits: Resource policy applied to the workload.
        """
        future = Future[ImageOutcome]()
        if len(self.calls) < 2:
            future.set_running_or_notify_cancel()
        self.calls[future] = lambda: function(root, entry, output, config, limits)
        return future

    def complete(
        self,
        pending: Iterable[Future[ImageOutcome]],
        *,
        timeout: float,
        return_when: Literal["FIRST_COMPLETED"],
    ) -> tuple[set[Future[ImageOutcome]], set[Future[ImageOutcome]]]:
        """Provide complete behavior for the test.

        Args:
            pending: Submitted futures still held by the pool owner.
            timeout: Upper bound on waiting, in seconds.
            return_when: Return when supplied by the current test fixture.
        """
        values = list(pending)
        self.peak = max(self.peak, len(values))
        first = values[0]
        if not first.running():
            first.set_running_or_notify_cancel()
        first.set_result(self.calls[first]())
        return {first}, set(values[1:])

    def shutdown(self, *, wait: bool, cancel_futures: bool) -> None:
        """Provide shutdown behavior for the test.

        Args:
            wait: Whether to exercise the wait case.
            cancel_futures: Whether to exercise the cancel futures case.
        """
        for future, work in self.calls.items():
            if future.running():
                future.set_result(work())
            elif not future.done():
                future.cancel()
        self.closed = True


def test_cancellation_drains_dispatched_work_and_proves_unstarted_items(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Check cancellation drains dispatched work and proves unstarted items.

    Args:
        tmp_path: Pytest-managed temporary workspace for the case.
        monkeypatch: Scoped fixture that restores changes after the test.
    """
    manifest = make_manifest(tmp_path / "inputs")
    pool = ControlledPool()
    cancelled = Event()
    monkeypatch.setattr(operational, "ProcessPoolExecutor", Mock(return_value=pool))

    def complete(
        pending: Iterable[Future[ImageOutcome]],
        *,
        timeout: float,
        return_when: Literal["FIRST_COMPLETED"],
    ) -> tuple[set[Future[ImageOutcome]], set[Future[ImageOutcome]]]:
        """Provide complete behavior for the test.

        Args:
            pending: Submitted futures still held by the pool owner.
            timeout: Upper bound on waiting, in seconds.
            return_when: Return when supplied by the current test fixture.
        """
        cancelled.set()
        return pool.complete(pending, timeout=timeout, return_when=return_when)

    monkeypatch.setattr(operational, "wait", complete)
    result = run_local(
        manifest.root,
        tmp_path / "output",
        TransformConfig(2, 2),
        2,
        cancelled=cancelled.is_set,
    )
    assert result.state == "CANCELLED"
    assert result.counts == {
        "succeeded": 2,
        "failed": 0,
        "unknown": 0,
        "not_started": 1,
    }
    assert pool.peak <= 4
    assert pool.closed
    assert inspect_execution(tmp_path / "output") == result


def test_uncertain_submission_is_unknown_and_never_inferred_from_output(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Check uncertain submission is unknown and never inferred from output.

    Args:
        tmp_path: Pytest-managed temporary workspace for the case.
        monkeypatch: Scoped fixture that restores changes after the test.
    """
    manifest = make_manifest(tmp_path / "inputs")
    pool = ControlledPool()
    original = pool.submit

    def submit(
        function: Callable[
            [Path, ManifestEntry, Path, TransformConfig, ResourceLimits], ImageOutcome
        ],
        root: Path,
        entry: ManifestEntry,
        output: Path,
        config: TransformConfig,
        limits: ResourceLimits,
    ) -> Future[ImageOutcome]:
        """Provide submit behavior for the test.

        Args:
            function: Callable used for function in this operation.
            root: Root directory containing the applicable input or owned files.
            entry: Manifest item identifying the input bytes and relative path.
            output: Destination under the caller's output namespace.
            config: Fixed image transformation and dimensions.
            limits: Resource policy applied to the workload.

        Raises:
            RuntimeError: private startup failure after possible dispatch.
        """
        original(function, root, entry, output, config, limits)
        raise RuntimeError("private startup failure after possible dispatch")

    monkeypatch.setattr(pool, "submit", submit)
    monkeypatch.setattr(operational, "ProcessPoolExecutor", Mock(return_value=pool))
    result = run_local(manifest.root, tmp_path / "output", TransformConfig(2, 2), 1)
    assert result.state == "FAILED"
    assert result.counts == {
        "succeeded": 0,
        "failed": 0,
        "unknown": 1,
        "not_started": 2,
    }
    assert len(list((tmp_path / "output").glob("*.png"))) == 1
    assert inspect_execution(tmp_path / "output") == result
    assert pool.closed


def test_startup_failure_before_submission_accounts_all_as_unstarted(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Check startup failure before submission accounts all as unstarted.

    Args:
        tmp_path: Pytest-managed temporary workspace for the case.
        monkeypatch: Scoped fixture that restores changes after the test.
    """
    manifest = make_manifest(tmp_path / "inputs")
    monkeypatch.setattr(
        operational,
        "ProcessPoolExecutor",
        Mock(side_effect=OSError("private startup failure")),
    )
    result = run_local(manifest.root, tmp_path / "output", TransformConfig(2, 2), 1)
    assert result.state == "FAILED"
    assert result.counts == {
        "succeeded": 0,
        "failed": 0,
        "unknown": 0,
        "not_started": 3,
    }


def test_shutdown_failure_prevents_terminal_receipt(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Check shutdown failure prevents terminal receipt.

    Args:
        tmp_path: Pytest-managed temporary workspace for the case.
        monkeypatch: Scoped fixture that restores changes after the test.
    """
    manifest = make_manifest(tmp_path / "inputs")
    pool = ControlledPool()
    failure = OSError("private shutdown failure")
    monkeypatch.setattr(operational, "ProcessPoolExecutor", Mock(return_value=pool))
    monkeypatch.setattr(operational, "wait", pool.complete)
    monkeypatch.setattr(
        operational,
        "_shutdown_pool",
        Mock(side_effect=failure),
    )
    with pytest.raises(WorkerExecutionError, match="unconfirmed") as caught:
        run_local(manifest.root, tmp_path / "output", TransformConfig(2, 2), 1)
    assert caught.value.__cause__ is failure
    assert not (tmp_path / "output" / "execution.json").exists()
    assert inspect_execution(tmp_path / "output").state == "UNCONFIRMED"


def test_parent_interrupt_remains_cooperative_cancellation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Check parent interrupt remains cooperative cancellation.

    Args:
        tmp_path: Pytest-managed temporary workspace for the case.
        monkeypatch: Scoped fixture that restores changes after the test.
    """
    manifest = make_manifest(tmp_path / "inputs")
    pool = ControlledPool()
    monkeypatch.setattr(operational, "ProcessPoolExecutor", Mock(return_value=pool))
    interrupted = False

    def interrupt_once(
        pending: Iterable[Future[ImageOutcome]],
        *,
        timeout: float,
        return_when: Literal["FIRST_COMPLETED"],
    ) -> tuple[set[Future[ImageOutcome]], set[Future[ImageOutcome]]]:
        """Inject the interrupt once scenario at this boundary.

        Args:
            pending: Submitted futures still held by the pool owner.
            timeout: Upper bound on waiting, in seconds.
            return_when: Return when supplied by the current test fixture.

        Raises:
            KeyboardInterrupt: Injected failure for this test path.
        """
        nonlocal interrupted
        if not interrupted:
            interrupted = True
            raise KeyboardInterrupt
        return pool.complete(pending, timeout=timeout, return_when=return_when)

    monkeypatch.setattr(operational, "wait", interrupt_once)
    result = run_local(manifest.root, tmp_path / "output", TransformConfig(2, 2), 2)
    assert result.state == "CANCELLED"
    assert result.cancel_requested
    assert result.error_code is None
    assert pool.closed
    assert inspect_execution(tmp_path / "output") == result


def test_receipt_failure_stops_publication_but_keeps_received_outcomes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Check receipt failure stops publication but keeps received outcomes.

    Args:
        tmp_path: Pytest-managed temporary workspace for the case.
        monkeypatch: Scoped fixture that restores changes after the test.
    """
    manifest = make_manifest(tmp_path / "inputs")
    pool = ControlledPool()
    publish = Mock(side_effect=OSError("private receipt failure"))
    monkeypatch.setattr(operational, "ProcessPoolExecutor", Mock(return_value=pool))
    monkeypatch.setattr(operational, "wait", pool.complete)
    monkeypatch.setattr(runner, "publish_outcome", publish)
    result = run_local(manifest.root, tmp_path / "output", TransformConfig(2, 2), 2)
    assert result.state == "FAILED"
    assert result.error_code == "receipt_failure"
    assert not result.cancel_requested
    assert result.counts == {
        "succeeded": 2,
        "failed": 0,
        "unknown": 0,
        "not_started": 1,
    }
    publish.assert_called_once()
    assert pool.closed
    assert inspect_execution(tmp_path / "output") == result


def test_collection_failure_drains_but_does_not_infer_acknowledgements(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Check collection failure drains but does not infer acknowledgements.

    Args:
        tmp_path: Pytest-managed temporary workspace for the case.
        monkeypatch: Scoped fixture that restores changes after the test.
    """
    manifest = make_manifest(tmp_path / "inputs")
    pool = ControlledPool()
    monkeypatch.setattr(operational, "ProcessPoolExecutor", Mock(return_value=pool))
    monkeypatch.setattr(
        operational, "wait", Mock(side_effect=ValueError("private wait failure"))
    )
    result = run_local(manifest.root, tmp_path / "output", TransformConfig(2, 2), 2)
    assert result.state == "FAILED"
    assert result.error_code == "worker_failure"
    assert not result.cancel_requested
    assert result.counts == {
        "succeeded": 0,
        "failed": 0,
        "unknown": 2,
        "not_started": 1,
    }
    assert len(list((tmp_path / "output").glob("*.png"))) == 2
    assert pool.closed
    assert inspect_execution(tmp_path / "output") == result


@pytest.mark.parametrize(
    "failure",
    [OSError("child failed"), BrokenProcessPool(), KeyboardInterrupt(), None],
    ids=["child-error", "broken-pool", "child-interrupt", "invalid-outcome"],
)
def test_child_failure_keeps_received_results_and_unknown_dispatched_work(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, failure: BaseException | None
) -> None:
    """Check child failure keeps received results and unknown dispatched work.

    Args:
        tmp_path: Pytest-managed temporary workspace for the case.
        monkeypatch: Scoped fixture that restores changes after the test.
        failure: Failure retained from the owned operation or supplied by the
            caller.
    """
    manifest = make_manifest(tmp_path / "inputs")
    pool = ControlledPool()
    monkeypatch.setattr(operational, "ProcessPoolExecutor", Mock(return_value=pool))

    def complete(
        pending: Iterable[Future[ImageOutcome]],
        *,
        timeout: float,
        return_when: Literal["FIRST_COMPLETED"],
    ) -> tuple[set[Future[ImageOutcome]], set[Future[ImageOutcome]]]:
        """Provide complete behavior for the test.

        Args:
            pending: Submitted futures still held by the pool owner.
            timeout: Upper bound on waiting, in seconds.
            return_when: Return when supplied by the current test fixture.
        """
        first, second, third = pending
        if failure is None:
            first.set_result(ImageOutcome("unmatched.png", error_code="invalid_image"))
        else:
            first.set_exception(failure)
        second.set_result(pool.calls[second]())
        return {first, second}, {third}

    monkeypatch.setattr(operational, "wait", complete)
    output = tmp_path / "output"
    result = run_local(manifest.root, output, TransformConfig(2, 2), 2)
    assert result.error_code == "worker_failure"
    assert not result.cancel_requested
    assert [item.state for item in result.items] == [
        "UNKNOWN",
        "SUCCEEDED",
        "NOT_STARTED",
    ]
    assert pool.closed
    assert inspect_execution(output) == result


def test_parent_collection_failure_keeps_cause_and_partial_receipt(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Check parent collection failure keeps cause and partial receipt.

    Args:
        tmp_path: Pytest-managed temporary workspace for the case.
        monkeypatch: Scoped fixture that restores changes after the test.
    """
    manifest = make_manifest(tmp_path / "inputs")
    pool = ControlledPool()
    failure = RuntimeError("parent future access failed")
    completed = 0
    monkeypatch.setattr(operational, "ProcessPoolExecutor", Mock(return_value=pool))

    def complete(
        pending: Iterable[Future[ImageOutcome]],
        *,
        timeout: float,
        return_when: Literal["FIRST_COMPLETED"],
    ) -> tuple[set[Future[ImageOutcome]], set[Future[ImageOutcome]]]:
        """Provide complete behavior for the test.

        Args:
            pending: Submitted futures still held by the pool owner.
            timeout: Upper bound on waiting, in seconds.
            return_when: Return when supplied by the current test fixture.
        """
        nonlocal completed
        done, remaining = pool.complete(
            pending, timeout=timeout, return_when=return_when
        )
        completed += 1
        if completed == 2:
            monkeypatch.setattr(next(iter(done)), "result", Mock(side_effect=failure))
        return done, remaining

    monkeypatch.setattr(operational, "wait", complete)
    output = tmp_path / "output"
    with pytest.raises(WorkerExecutionError, match="controller") as caught:
        run_local(manifest.root, output, TransformConfig(2, 2), 2)
    assert caught.value.__cause__ is failure
    assert pool.closed
    assert not (output / "execution.json").exists()
    receipt = inspect_execution(output)
    assert receipt.state == "UNCONFIRMED"
    assert [item.state for item in receipt.items] == ["SUCCEEDED", "UNKNOWN", "UNKNOWN"]


@pytest.mark.parametrize(
    ("failure", "state", "cancel_requested"),
    [
        (RuntimeError("private unsupported runtime"), "FAILED", False),
        (KeyboardInterrupt(), "CANCELLED", True),
    ],
)
def test_startup_check_failure_closes_the_constructed_pool(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    failure: BaseException,
    state: str,
    cancel_requested: bool,
) -> None:
    """Check startup check failure closes the constructed pool.

    Args:
        tmp_path: Pytest-managed temporary workspace for the case.
        monkeypatch: Scoped fixture that restores changes after the test.
        failure: Failure retained from the owned operation or supplied by the
            caller.
        state: Current or requested lifecycle state.
        cancel_requested: Whether the controller recorded cancellation intent.
    """
    manifest = make_manifest(tmp_path / "inputs")
    pool = ControlledPool()
    monkeypatch.setattr(operational, "ProcessPoolExecutor", Mock(return_value=pool))
    monkeypatch.setattr(operational, "check_startup_support", Mock(side_effect=failure))
    result = run_local(manifest.root, tmp_path / "output", TransformConfig(2, 2), 2)
    assert result.state == state
    assert result.cancel_requested is cancel_requested
    assert result.error_code == (None if cancel_requested else "worker_failure")
    assert result.counts == {
        "succeeded": 0,
        "failed": 0,
        "unknown": 0,
        "not_started": 3,
    }
    assert not pool.calls
    assert pool.closed
    assert inspect_execution(tmp_path / "output") == result
