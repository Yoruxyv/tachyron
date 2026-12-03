# Copyright (c) 2026 Hans Valerie
"""Tie spawn workers to their controller without searching the process table."""

import multiprocessing
import os
import signal
import sys
import threading
from collections.abc import Callable, Generator
from contextlib import ExitStack, contextmanager
from functools import partial
from multiprocessing.connection import wait

if sys.platform == "win32":
    from multiprocessing.synchronize import Semaphore

    from tachyron.workers._windows_job import join_worker_job, worker_job

    def _initialize_windows_worker(
        slots: tuple[tuple[str, Semaphore], ...], initialize: Callable[[], None]
    ) -> None:
        """Claim a private Windows job slot before running the worker initializer.

        Args:
            slots: Controller-created job names and their enrollment semaphores.
            initialize: Worker initializer invoked only after process containment is
                established.

        Raises:
            RuntimeError: No Windows worker containment slot is available.
        """
        for name, available in slots:
            if available.acquire(block=False):
                join_worker_job(name)
                initialize()
                return
        raise RuntimeError("No Windows worker containment slot is available")
else:

    def _watch_parent(sentinel: int) -> None:
        """Wait for controller death and terminate the worker's own process group.

        Args:
            sentinel: Waitable spawn controller sentinel.
        """
        wait([sentinel])
        # The live session leader keeps this process-group identity from being reused.
        os.killpg(os.getpgrp(), signal.SIGKILL)

    def _initialize_posix_worker(initialize: Callable[[], None]) -> None:
        """Start a private process group and observe the spawn controller before
        initializing the worker.

        Args:
            initialize: Worker initializer invoked only after process containment is
                established.

        Raises:
            RuntimeError: Spawned worker has no controller sentinel.
        """
        parent = multiprocessing.parent_process()
        if parent is None:
            raise RuntimeError("Spawned worker has no controller sentinel")
        os.setsid()
        threading.Thread(
            target=_watch_parent, args=(parent.sentinel,), daemon=True
        ).start()
        initialize()


@contextmanager
def worker_initializer(
    initialize: Callable[[], None],
    workers: int,
) -> Generator[Callable[[], None]]:
    """Supply a spawn initializer. Keep this context open through pool shutdown.

    Args:
        initialize: Worker initializer invoked only after process containment is
            established.
        workers: Requested process count.

    Yields:
        Values produced by the iterator in observation order.
    """
    if sys.platform == "win32":
        context = multiprocessing.get_context("spawn")
        with ExitStack() as jobs:
            # A populated job cannot span workers from incompatible job hierarchies.
            slots = tuple(
                (jobs.enter_context(worker_job()), context.Semaphore(1))
                for _ in range(workers)
            )
            yield partial(_initialize_windows_worker, slots, initialize)
    else:
        yield partial(_initialize_posix_worker, initialize)
