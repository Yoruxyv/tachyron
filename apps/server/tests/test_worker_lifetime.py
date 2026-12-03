# Copyright (c) 2026 Hans Valerie
"""Real spawn regression for controller loss with an active worker and descendant."""

import json
import multiprocessing
import os
import sys
from collections.abc import Callable
from functools import partial
from multiprocessing.process import BaseProcess
from multiprocessing.synchronize import Event
from pathlib import Path
from time import monotonic, sleep

import psutil
import pytest
from PIL import Image

from tachyron.execution import inspect_execution, run_local
from tachyron.execution.diagnostics import diagnose_execution
from tachyron.processing import (
    ImageOutcome,
    ManifestEntry,
    ResourceLimits,
    TransformConfig,
    process_image,
)
from tachyron.workers import operational
from tachyron.workers._lifetime import worker_initializer

if sys.platform == "win32":
    from multiprocessing.synchronize import Semaphore

    from tachyron.workers._windows_job import join_worker_job, worker_job


def _process_with_descendant(
    marker: Path,
    root: Path,
    entry: ManifestEntry,
    output: Path,
    config: TransformConfig,
    limits: ResourceLimits,
) -> ImageOutcome:
    """Provide process with descendant behavior for the test.

    Args:
        marker: Marker supplied by the current test fixture.
        root: Root directory containing the applicable input or owned files.
        entry: Manifest item identifying the input bytes and relative path.
        output: Destination under the caller's output namespace.
        config: Fixed image transformation and dimensions.
        limits: Resource policy applied to the workload.

    Returns:
        One image result, with either a published output or a safe error code.
    """
    if entry.relative_path == "b.png":
        child = multiprocessing.get_context("spawn").Process(target=sleep, args=(35,))
        try:
            child.start()
            temporary = marker.with_suffix(".tmp")
            temporary.write_text(json.dumps([os.getpid(), child.pid]), encoding="utf-8")
            temporary.replace(marker)
            child.join(30)
        finally:
            _stop_probe(child)
    return process_image(root, entry, output, config, limits)


def _run_controller(root: Path, output: Path, marker: Path) -> None:
    # Replace only the test task. The real runner, pool initializer and receipts stay in use.
    """Provide run controller behavior for the test.

    Args:
        root: Root directory containing the applicable input or owned files.
        output: Destination under the caller's output namespace.
        marker: Marker supplied by the current test fixture.
    """
    operational.process_image = partial(_process_with_descendant, marker)
    run_local(root, output, TransformConfig(2, 2), 1, telemetry=True)


def _live(process: psutil.Process) -> bool:
    """Provide live behavior for the test.

    Args:
        process: Process whose identity or lifetime is being observed.

    Returns:
        True when the check described above succeeds, otherwise False.
    """
    try:
        return process.is_running() and process.status() != psutil.STATUS_ZOMBIE
    except psutil.NoSuchProcess:
        return False


def _wait_for_acknowledgement(controller: BaseProcess, marker: Path, ack: Path) -> None:
    """Provide wait for acknowledgement behavior for the test.

    Args:
        controller: Controller supplied by the current test fixture.
        marker: Marker supplied by the current test fixture.
        ack: Ack supplied by the current test fixture.
    """
    deadline = monotonic() + 15
    while controller.is_alive() and monotonic() < deadline:
        if marker.is_file() and ack.is_file():
            return
        sleep(0.02)
    pytest.fail("The controller never acknowledged an image with a live descendant")


def _wait_for_exit(processes: tuple[psutil.Process, ...]) -> None:
    """Provide wait for exit behavior for the test.

    Args:
        processes: Processes owned by the current executor.
    """
    deadline = monotonic() + 8
    while monotonic() < deadline and any(_live(process) for process in processes):
        sleep(0.02)


def _stop_probe(process: BaseProcess) -> None:
    """Provide stop probe behavior for the test.

    Args:
        process: Process whose identity or lifetime is being observed.
    """
    if process.pid is not None:
        if process.is_alive():
            process.kill()
        process.join(8)
        process.close()


@pytest.mark.spawn
def test_forced_controller_exit_stops_owned_worker_tree(tmp_path: Path) -> None:
    """Check forced controller exit stops owned worker tree.

    Args:
        tmp_path: Pytest-managed temporary workspace for the case.
    """
    root = tmp_path / "input"
    root.mkdir()
    for name in ("a.png", "b.png", "c.png"):
        with Image.new("RGB", (3, 2), "red") as image:
            image.save(root / name)

    output = tmp_path / "interrupted"
    marker = tmp_path / "descendant.json"
    context = multiprocessing.get_context("spawn")
    controller = context.Process(target=_run_controller, args=(root, output, marker))
    unrelated = context.Process(target=sleep, args=(40,))
    owned: dict[int, psutil.Process] = {}

    try:
        unrelated.start()
        controller.start()
        assert controller.pid is not None
        controller_identity = psutil.Process(controller.pid)
        _wait_for_acknowledgement(controller, marker, output / "records/00000.json")
        owned.update(
            (child.pid, child) for child in controller_identity.children(recursive=True)
        )
        worker_pid, descendant_pid = json.loads(marker.read_text(encoding="utf-8"))
        workers = owned[worker_pid], owned[descendant_pid]
        assert all(_live(process) for process in workers)
        assert workers[1].parent() == workers[0]
        assert not (output / "execution.json").exists()

        controller.kill()
        controller.join(8)
        assert not controller.is_alive()
        _wait_for_exit(workers)
        assert not any(_live(process) for process in workers)
        assert unrelated.is_alive()

        result = inspect_execution(output)
        assert result.state == "UNCONFIRMED"
        assert result.processing_seconds is None
        assert result.counts == {
            "succeeded": 1,
            "failed": 0,
            "unknown": 2,
            "not_started": 0,
        }
        without_report = diagnose_execution(output)
        summary = diagnose_execution(output, controller_exited=True)
        assert without_report.controller_exit == "not_established"
        assert summary.controller_exit == "reported_by_operator"
        assert summary.state == without_report.state == "UNCONFIRMED"
        assert summary.cancel_requested is None
        assert (
            summary.work
            == without_report.work
            == {
                "acknowledged": 1,
                "succeeded": 1,
                "failed": 0,
                "unknown": 2,
                "not_started": 0,
                "pending": 0,
            }
        )
        assert summary.telemetry.status == "missing"
        assert not summary.telemetry.observed_worker_exits
        outcome = result.items[0].outcome
        assert outcome is not None
        assert outcome.output_name is not None
        with Image.open(output / outcome.output_name) as image:
            assert image.size == (2, 2)
            image.verify()
    finally:
        _stop_probe(controller)
        # Only identities captured from this test's live controller can be cleaned up here.
        for child in owned.values():
            if _live(child):
                child.kill()
        _wait_for_exit(tuple(owned.values()))
        _stop_probe(unrelated)

    recovered = run_local(root, tmp_path / "recovered", TransformConfig(2, 2), 1)
    assert recovered.state == "COMPLETED"
    assert recovered.counts["succeeded"] == 3


def _delay_enrollment(
    ready: Event, release: Event, initialize: Callable[[], None]
) -> None:
    """Provide delay enrollment behavior for the test.

    Args:
        ready: Ready supplied by the current test fixture.
        release: Release supplied by the current test fixture.
        initialize: Worker initializer invoked only after process containment is
            established.
    """
    ready.set()
    if release.wait(20):
        initialize()


def _start_unenrolled_worker(ready: Event, release: Event) -> None:
    """Provide start unenrolled worker behavior for the test.

    Args:
        ready: Ready supplied by the current test fixture.
        release: Release supplied by the current test fixture.
    """
    context = multiprocessing.get_context("spawn")
    with worker_initializer(partial(sleep, 25), 1) as initialize:
        worker = context.Process(
            target=_delay_enrollment, args=(ready, release, initialize)
        )
        try:
            worker.start()
            worker.join(45)
        finally:
            _stop_probe(worker)


@pytest.mark.spawn
def test_worker_exits_if_controller_dies_before_enrollment() -> None:
    """Check worker exits if controller dies before enrollment."""
    context = multiprocessing.get_context("spawn")
    ready, release = context.Event(), context.Event()
    controller = context.Process(target=_start_unenrolled_worker, args=(ready, release))
    owned: tuple[psutil.Process, ...] = ()
    try:
        controller.start()
        assert controller.pid is not None
        identity = psutil.Process(controller.pid)
        assert ready.wait(15)
        owned = tuple(identity.children())
        assert len(owned) == 1
        assert _live(owned[0])

        controller.kill()
        controller.join(8)
        assert not controller.is_alive()
        release.set()
        _wait_for_exit(owned)
        assert not _live(owned[0])
    finally:
        _stop_probe(controller)
        for worker in owned:
            if _live(worker):
                worker.kill()
        _wait_for_exit(owned)


if sys.platform == "win32":

    def _hold_enrolled(ready: Semaphore) -> None:
        """Provide hold enrolled behavior for the test.

        Args:
            ready: Ready supplied by the current test fixture.
        """
        ready.release()
        sleep(30)

    def _initialize_in_job(parent_job: str, initialize: Callable[[], None]) -> None:
        """Provide initialize in job behavior for the test.

        Args:
            parent_job: Parent job supplied by the current test fixture.
            initialize: Worker initializer invoked only after process containment is
                established.
        """
        join_worker_job(parent_job)
        initialize()

    @pytest.mark.spawn
    def test_windows_workers_can_enroll_from_different_job_hierarchies() -> None:
        """Check windows workers can enroll from different job hierarchies."""
        context = multiprocessing.get_context("spawn")
        ready = context.Semaphore(0)
        children: list[BaseProcess] = []
        with worker_job() as first, worker_job() as second:
            try:
                with worker_initializer(
                    partial(_hold_enrolled, ready), 2
                ) as initialize:
                    for parent_job in (first, second):
                        child = context.Process(
                            target=_initialize_in_job, args=(parent_job, initialize)
                        )
                        children.append(child)
                        child.start()
                        assert ready.acquire(timeout=10)
                    assert all(child.is_alive() for child in children)
                # Closing the worker jobs must kill both while the parent jobs stay open.
                for child in children:
                    child.join(8)
                    assert not child.is_alive()
            finally:
                for child in children:
                    _stop_probe(child)
