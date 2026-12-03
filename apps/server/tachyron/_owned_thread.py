# Copyright (c) 2026 Hans Valerie
"""Keep ASGI-owned synchronous work alive until it settles."""

import asyncio
from collections.abc import Callable
from contextvars import copy_context
from functools import partial
from typing import Never, TypeVar

T = TypeVar("T")


def raise_cancellation(
    cancellation: asyncio.CancelledError, failure: BaseException
) -> Never:
    """Propagate the original cancellation with all observed failures as its cause.

    Args:
        cancellation: Cancellation already caught by the owner, if any.
        failure: Failure retained from the owned operation or supplied by the
            caller.
    """
    previous = cancellation.__cause__
    if previous is not None:
        failure = BaseExceptionGroup(
            "Owned work and cleanup failed", [previous, failure]
        )
    raise cancellation from failure


async def owned_thread(
    work: Callable[[], T], *, cancellation: asyncio.CancelledError | None = None
) -> T:
    """Await one thread to completion, retaining cancellation across cleanup.

    Supply an existing cancellation when calling from an unwinding scope.
    A failed thread remains visible as a cause if the owner was cancelled.

    Args:
        work: Synchronous callable to run in the owner's executor context.
        cancellation: Cancellation already caught by the owner, if any.
    """
    # A loop-wide task cancellation must leave the thread's completion observable.
    in_context = partial(copy_context().run, work)
    completion = asyncio.get_running_loop().run_in_executor(None, in_context)
    while not completion.done():
        try:
            # Waiting for completion does not cancel the thread or deliver its error.
            await asyncio.wait((completion,))
        except asyncio.CancelledError as interrupted:
            cancellation = interrupted if cancellation is None else cancellation

    if cancellation is None:
        return completion.result()
    failure = None if completion.cancelled() else completion.exception()
    if failure is None:
        raise cancellation
    raise_cancellation(cancellation, failure)
