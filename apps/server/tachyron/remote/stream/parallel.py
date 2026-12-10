# Copyright (c) 2026 Hans Valerie
"""Own two raw stream delivery permits under a single consumer lifetime."""

import asyncio
from dataclasses import dataclass, replace
from threading import Event as StopEvent
from typing import TypeVar

from nats.aio.msg import Msg
from nats.errors import TimeoutError as NATSTimeout
from nats.js import JetStreamContext

from tachyron.processing.dataset import dataset_root
from tachyron.remote import wire
from tachyron.remote.ledger import Ledger
from tachyron.remote.storage import BatchConflictError
from tachyron.remote.stream.broker import check_profile
from tachyron.remote.stream.consumer import (
    StreamState,
    Workers,
    _acknowledge,
    _defer,
    _deliver_event,
    _existing_outcome,
    _invalid_delivery,
    emit,
)
from tachyron.remote.stream.events import CONSUMER, MAX_MESSAGE, STREAM, Event

_NAMES = ("worker1", "worker2")
_SLOTS = 2
_PROGRESS_SECONDS = 2
_RPC_LIMIT = 3 * wire.MAX_WORKERS // _SLOTS
_T = TypeVar("_T")


@dataclass(frozen=True, slots=True)
class _Slot:
    name: str
    state: StreamState
    workers: Workers


@dataclass(frozen=True, slots=True)
class _Held:
    sequence: int
    key: str
    digest: str
    slot: _Slot | None
    job: asyncio.Task[None]


def _slots(state: StreamState, workers: Workers, second: str) -> tuple[_Slot, ...]:
    host, _, port = workers.address.rpartition(":")
    if not host or port != "5443" or second != f"{host}:5444":
        raise ValueError(
            "Two-slot streams require matching internal ports 5443 and 5444"
        )
    if (
        set(workers.pins) != set(_NAMES)
        or len(set(workers.pins.values())) != _SLOTS
        or not all(wire.DIGEST.fullmatch(pin) for pin in workers.pins.values())
    ):
        raise ValueError("Two-slot streams require the two stock worker pins")
    slots: list[_Slot] = []
    for name, address in zip(_NAMES, (workers.address, second), strict=True):
        sources = state.sources / name
        sources.mkdir(mode=0o700, exist_ok=True)
        slots.append(
            _Slot(
                name,
                replace(state, sources=dataset_root(sources)),
                replace(
                    workers,
                    address=address,
                    pins={name: workers.pins[name]},
                    rpc_limit=_RPC_LIMIT,
                ),
            )
        )
    return tuple(slots)


async def _progress(
    msg: Msg,
    job: asyncio.Future[_T],
    stop: StopEvent,
) -> None:
    while not job.done() and not stop.is_set():
        await asyncio.wait({job}, timeout=_PROGRESS_SECONDS)
        if not job.done() and not stop.is_set():
            await msg.in_progress()


async def _duplicate(
    msg: Msg,
    event: Event,
    owner: _Held,
    state: StreamState,
    ledger: Ledger,
    stop: StopEvent,
) -> None:
    sequence = msg.metadata.sequence.stream
    emit({"sequence": sequence, "event": event.key, "status": "duplicate_parked"})
    await _progress(msg, owner.job, stop)
    if stop.is_set():
        return
    # The leader's completion is only a gate to acquiring its released volume.
    # Verify the duplicate's own sealed input and serial terminal row.
    reading = asyncio.create_task(
        asyncio.to_thread(_existing_outcome, event, state, ledger)
    )
    try:
        await _progress(msg, reading, stop)
        outcome = await asyncio.shield(reading)
    except BatchConflictError:
        if not stop.is_set():
            emit(
                await _defer(
                    msg, sequence, event.key, "identity_conflict_retained", None, None
                )
            )
        return
    except BaseException:
        stop.set()
        await _join({reading}, propagate=False)
        raise
    if stop.is_set():
        return
    if outcome is None:
        receipt = await _defer(
            msg, sequence, event.key, "unresolved_retained", None, None
        )
    else:
        receipt = await _acknowledge(msg, sequence, event.key, outcome, None, None)
    emit(receipt)


async def _job(
    msg: Msg,
    event: Event,
    slot: _Slot | None,
    owner: _Held | None,
    state: StreamState,
    ledger: Ledger,
    stop: StopEvent,
) -> None:
    try:
        if owner is not None:
            await _duplicate(msg, event, owner, state, ledger, stop)
        elif slot is not None:
            receipt = await _deliver_event(
                msg, event, slot.state, ledger, slot.workers, stop, stop_before_ack=True
            )
            emit({**receipt, "slot": slot.name})
    except BaseException:
        stop.set()
        raise


async def _join(jobs: set[asyncio.Task[_T]], *, propagate: bool) -> None:
    # Canceling the caller must never cancel a to_thread wrapper or release
    # the surrounding ledger and directory guards before the thread returns.
    joined = asyncio.gather(*jobs, return_exceptions=True)
    interrupted = False
    while not joined.done():
        try:
            await asyncio.shield(joined)
        except asyncio.CancelledError:
            interrupted = True
    if interrupted:
        raise asyncio.CancelledError
    if propagate:
        for result in joined.result():
            if isinstance(result, BaseException):
                raise result


def _retire(held: dict[int, _Held]) -> None:
    for sequence, delivery in tuple(held.items()):
        if delivery.job.done():
            del held[sequence]
            delivery.job.result()


async def _schedule(
    msg: Msg,
    held: dict[int, _Held],
    slots: tuple[_Slot, ...],
    state: StreamState,
    ledger: Ledger,
    stop: StopEvent,
) -> None:
    sequence = msg.metadata.sequence.stream
    try:
        event = Event.decode(msg.subject, msg.data)
    except (TypeError, ValueError):
        emit(await _invalid_delivery(msg))
        return
    key, digest = event.key, event.digest
    owner = next((item for item in held.values() if item.key == key), None)
    if owner is not None and owner.digest != digest:
        emit(await _defer(msg, sequence, key, "identity_conflict_retained", None, None))
        return
    occupied = {item.slot.name for item in held.values() if item.slot is not None}
    slot = (
        None if owner is not None else next(s for s in slots if s.name not in occupied)
    )
    job = asyncio.create_task(_job(msg, event, slot, owner, state, ledger, stop))
    held[sequence] = _Held(sequence, key, digest, slot, job)


async def consume_two(
    js: JetStreamContext,
    state: StreamState,
    ledger: Ledger,
    workers: Workers,
    second: str,
    stop: StopEvent,
) -> None:
    """Pull at most two deliveries and retire all jobs before yielding ownership."""
    slots = _slots(state, workers, second)
    await check_profile(js)
    subscription = await js.pull_subscribe_bind(
        consumer=CONSUMER,
        stream=STREAM,
        pending_msgs_limit=_SLOTS,
        pending_bytes_limit=_SLOTS * MAX_MESSAGE,
    )
    held: dict[int, _Held] = {}
    try:
        while not stop.is_set():
            _retire(held)
            if len(held) >= _SLOTS:
                await asyncio.wait(
                    {item.job for item in held.values()},
                    timeout=0.1,
                    return_when=asyncio.FIRST_COMPLETED,
                )
                continue
            # Only this dispatcher fetches. Its outstanding request occupies
            # the unfilled permit until a delivery or timeout is returned.
            try:
                (msg,) = await subscription.fetch(1, timeout=1)
            except NATSTimeout:
                continue
            if any(
                item.sequence == msg.metadata.sequence.stream for item in held.values()
            ):
                raise wire.IndeterminateError(
                    "Stream delivery lease redelivered while held"
                )
            _retire(held)
            if not stop.is_set():
                await _schedule(msg, held, slots, state, ledger, stop)
    except BaseException:
        stop.set()
        await _join({item.job for item in held.values()}, propagate=False)
        raise
    else:
        stop.set()
        await _join({item.job for item in held.values()}, propagate=True)
