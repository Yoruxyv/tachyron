# Copyright (c) 2026 Hans Valerie
"""Consume bounded deliveries using the existing durable batch execution contract."""

import asyncio
import json
import sys
import time
from _thread import LockType
from collections.abc import Mapping
from dataclasses import dataclass, field, replace
from pathlib import Path
from threading import Event as StopEvent
from threading import Lock
from typing import TYPE_CHECKING

import grpc
from nats.aio.msg import Msg
from nats.errors import Error as NATSError
from nats.errors import TimeoutError as NATSTimeout
from nats.js import JetStreamContext
from nats.js.errors import NotFoundError

from tachyron.distributed.stream_observations import DeliveryObservation
from tachyron.processing import DatasetManifest, ManifestEntry
from tachyron.processing.dataset import dataset_root, manifest_digest
from tachyron.processing.models import DEFAULT_LIMITS
from tachyron.remote import wire
from tachyron.remote.coordinator import listener
from tachyron.remote.durable import DurableBatch, verify_terminal_blob
from tachyron.remote.ledger import Ledger, Task
from tachyron.remote.storage import BatchConflictError, durable_write, own_volume
from tachyron.remote.stream.broker import ALERT_STREAM, check_profile
from tachyron.remote.stream.events import (
    CONSUMER,
    MAX_MESSAGE,
    STREAM,
    Event,
    bind_pipeline,
)

if TYPE_CHECKING:
    from tachyron.distributed.observations import Observations

MAX_EVENTS = 256
OUTPUT_BUDGET = 1024 * 1024
CHECKPOINT_LIMIT = 64
_SOURCE = "source"


class DeferredDeliveryError(RuntimeError):
    """Processing left the accepted delivery outstanding."""


class EventCapacityError(DeferredDeliveryError):
    """The coordinator cannot stage another logical event."""


@dataclass(frozen=True, slots=True)
class Workers:
    """Retain the existing batch mTLS boundary for the active event."""

    address: str
    credentials: grpc.ServerCredentials
    pins: Mapping[str, str]
    timeout: int = 330
    rpc_limit: int | None = None


@dataclass(frozen=True, slots=True)
class StreamState:
    """One privately locked coordinator namespace with bounded local storage."""

    sources: Path
    events: Path
    pipeline: str = wire.PIPELINE
    admission: LockType = field(default_factory=Lock, compare=False, repr=False)

    @classmethod
    def open(cls, root: Path, pipeline: str = wire.PIPELINE) -> "StreamState":
        """Verify coordinator-owned locations once under the root ownership lock."""
        sources, events = root / "source", root / "events"
        bind_pipeline(root, pipeline, legacy=sources.exists() or events.exists())
        for path in (sources, events):
            path.mkdir(mode=0o700, exist_ok=True)
            dataset_root(path)
        return cls(sources, events, pipeline)

    def manifest(self, event: Event, *, stage: bool) -> DatasetManifest:
        """Use a fixed owned staging filename, never a caller-supplied path."""
        if stage:
            durable_write(self.sources / _SOURCE, event.image)
        entries = (ManifestEntry(_SOURCE, len(event.image), event.digest),)
        return DatasetManifest(
            self.sources, entries, manifest_digest(entries), DEFAULT_LIMITS
        )

    def admit(self, event: Event) -> Path:
        """Apply a distinct-event cap without deleting accepted work or result bytes."""
        if event.pipeline != self.pipeline:
            raise BatchConflictError("Event pipeline differs from the stream")
        path = self.events / event.key
        with self.admission:
            if not path.exists():
                if sum(1 for _ in self.events.iterdir()) >= MAX_EVENTS:
                    raise EventCapacityError("Coordinator event storage is full")
                path.mkdir(mode=0o700)
        return path


def _wait_for_result(
    batch: DurableBatch,
    workers: Workers,
    stop: StopEvent,
    observer: "Observations | None",
) -> None:
    if batch.done():
        return
    deadline = time.monotonic() + workers.timeout
    sample_at = 0.0
    if observer is not None:
        observer.release(batch)
    with listener(
        batch, workers.address, workers.credentials, rpc_limit=workers.rpc_limit
    ):
        while not batch.done():
            if stop.wait(0.1) or time.monotonic() >= deadline:
                raise DeferredDeliveryError("Worker processing did not complete")
            if observer is not None and time.monotonic() >= sample_at:
                observer.observe(batch)
                sample_at = time.monotonic() + 1


def _process(
    event: Event,
    state: StreamState,
    ledger: Ledger,
    workers: Workers,
    stop: StopEvent,
    observer: "Observations | None",
) -> Task:
    if stop.is_set():
        raise DeferredDeliveryError("Consumer stopped before admission")
    path = state.admit(event)
    with own_volume(path) as volume:
        manifest = state.manifest(event, stage=True)
        batch = DurableBatch(
            ledger,
            volume,
            event.key,
            manifest,
            wire.transform(event.pipeline),
            workers.pins,
            output_budget=OUTPUT_BUDGET,
            on_transition=observer.transition if observer is not None else None,
            on_stale_upload=observer.stale_upload if observer is not None else None,
        )
        _wait_for_result(batch, workers, stop, observer)
        task = batch.confirmed_outcome(0)
        if task is None:
            raise wire.IndeterminateError("Terminal Cassandra outcome is unconfirmed")
        if observer is not None:
            observer.observe(batch)
            observer.confirmed_terminal(event.key)
        return task


async def _settle_delivery(
    msg: Msg,
    event: Event,
    state: StreamState,
    ledger: Ledger,
    workers: Workers,
    stop: StopEvent,
    observer: "Observations | None" = None,
) -> Task:
    processing = asyncio.create_task(
        asyncio.to_thread(_process, event, state, ledger, workers, stop, observer)
    )
    try:
        while not processing.done():
            await asyncio.wait({processing}, timeout=2)
            if not processing.done():
                await msg.in_progress()
        return await processing
    except BaseException:
        # Loss of the broker connection must not leave a background owner using a closed ledger.
        if not processing.done():
            stop.set()
            await asyncio.gather(processing, return_exceptions=True)
        else:
            processing.exception()
        raise


async def _delivery(
    msg: Msg,
    state: StreamState,
    ledger: Ledger,
    workers: Workers,
    stop: StopEvent,
    observer: "Observations | None" = None,
) -> dict[str, object]:
    try:
        event = Event.decode(msg.subject, msg.data)
    except (TypeError, ValueError):
        return await _invalid_delivery(msg, observer)
    return await _deliver_event(msg, event, state, ledger, workers, stop, observer)


async def _invalid_delivery(
    msg: Msg, observer: "Observations | None" = None
) -> dict[str, object]:
    sequence = msg.metadata.sequence.stream
    await msg.nak(delay=2)
    if observer is not None:
        observer.stream_event(
            DeliveryObservation(
                sequence, msg.metadata.num_delivered, "invalid_event_retained"
            )
        )
    return {"sequence": sequence, "status": "invalid_event_retained"}


async def _deliver_event(
    msg: Msg,
    event: Event,
    state: StreamState,
    ledger: Ledger,
    workers: Workers,
    stop: StopEvent,
    observer: "Observations | None" = None,
    *,
    stop_before_ack: bool = False,
) -> dict[str, object]:
    sequence = msg.metadata.sequence.stream
    emit({"sequence": sequence, "event": event.key, "status": "delivered"})
    trace = None
    if observer is not None:
        observer.delivery(event.key)
        trace = DeliveryObservation(
            sequence,
            msg.metadata.num_delivered,
            "delivered",
            event.key,
            event.generation,
        )
        observer.stream_event(trace)
    try:
        task = await _settle_delivery(
            msg, event, state, ledger, workers, stop, observer
        )
    except BatchConflictError:
        return await _defer(
            msg, sequence, event.key, "identity_conflict_retained", observer, trace
        )
    except DeferredDeliveryError as error:
        outcome = (
            "capacity_deferred"
            if isinstance(error, EventCapacityError)
            else "unresolved_retained"
        )
        return await _defer(msg, sequence, event.key, outcome, observer, trace)
    except (wire.IndeterminateError, NATSError, OSError):
        if observer is not None and trace is not None:
            observer.stream_event(replace(trace, status="processing_indeterminate"))
        raise
    if stop_before_ack and stop.is_set():
        return {
            "sequence": sequence,
            "event": event.key,
            "status": "unresolved_retained",
        }
    return await _acknowledge(msg, sequence, event.key, task, observer, trace)


async def _defer(
    msg: Msg,
    sequence: int,
    key: str,
    status: str,
    observer: "Observations | None",
    trace: DeliveryObservation | None,
) -> dict[str, object]:
    await msg.nak(delay=2)
    if observer is not None and trace is not None:
        observer.stream_event(replace(trace, status=status))
    cli_status = "unresolved_retained" if status == "capacity_deferred" else status
    return {"sequence": sequence, "event": key, "status": cli_status}


async def _acknowledge(
    msg: Msg,
    sequence: int,
    key: str,
    task: Task,
    observer: "Observations | None",
    trace: DeliveryObservation | None,
) -> dict[str, object]:
    if trace is not None:
        trace = replace(
            trace,
            terminal=task.state,
            attempt=task.attempt,
            result_digest=task.digest or None,
        )
    try:
        await msg.ack_sync(timeout=2)
    except NATSError:
        if observer is not None and trace is not None:
            observer.stream_event(replace(trace, status="ack_indeterminate"))
        emit({"sequence": sequence, "event": key, "status": "ack_indeterminate"})
        raise
    if observer is not None and trace is not None:
        observer.stream_event(replace(trace, status="acknowledged"))
    return {
        "sequence": sequence,
        "event": key,
        "status": "acknowledged",
        "outcome": task.state,
        "attempt": task.attempt,
        "digest": task.digest,
    }


async def consume(
    js: JetStreamContext,
    state: StreamState,
    ledger: Ledger,
    workers: Workers,
    stop: StopEvent,
    observer: "Observations | None" = None,
    *,
    clustered: bool = False,
) -> None:
    """Process sequential deliveries and surface uncertain broker acknowledgements."""
    await check_profile(js, clustered=clustered)
    subscription = await js.pull_subscribe_bind(
        consumer=CONSUMER,
        stream=STREAM,
        pending_msgs_limit=2,
        pending_bytes_limit=2 * MAX_MESSAGE,
    )
    while not stop.is_set():
        try:
            (msg,) = await subscription.fetch(1, timeout=1)
        except NATSTimeout:
            continue
        outcome = await _delivery(msg, state, ledger, workers, stop, observer)
        emit(outcome)


def emit(row: Mapping[str, object]) -> None:
    """Write one CLI receipt without payload, credentials, or filesystem paths."""
    sys.stdout.write(json.dumps(dict(row), sort_keys=True) + "\n")
    sys.stdout.flush()


def _existing_outcome(event: Event, state: StreamState, ledger: Ledger) -> Task | None:
    if event.pipeline != state.pipeline:
        raise BatchConflictError("Event pipeline differs from the stream")
    path = state.events / event.key
    if not path.is_dir():
        return None
    with own_volume(path) as volume:
        if not volume.admitted:
            return None
        manifest = state.manifest(event, stage=False)
        retained, _, seal = volume.seal(
            event.key, manifest, wire.transform(event.pipeline)
        )
        ledger.admit(event.key, seal, resume=True)
        task = ledger.read_task(event.key, 0)
        if task.state in ("queued", "active"):
            return None
        verify_terminal_blob(volume, 0, task, retained.entries[0])
        return task


async def _retained_event(js: JetStreamContext, sequence: int) -> Event | None:
    try:
        message = await js.get_msg(STREAM, seq=sequence)
    except NotFoundError:
        return None
    if message.seq != sequence or message.data is None or message.subject is None:
        raise wire.IndeterminateError("Broker replay returned an unexpected record")
    return Event.decode(message.subject, message.data)


async def reconcile(
    js: JetStreamContext,
    state: StreamState,
    ledger: Ledger,
    start: int,
    through: int,
    *,
    prune: bool,
    clustered: bool = False,
) -> None:
    """Inspect a bounded checkpoint or delete only proven, acknowledged terminal records."""
    if not 1 <= start <= through or through - start >= CHECKPOINT_LIMIT:
        raise ValueError("Specify a checkpoint range of at most 64 positive sequences")
    _, consumer = await check_profile(js, clustered=clustered)
    if prune and (
        consumer.ack_floor is None or through > consumer.ack_floor.stream_seq
    ):
        raise ValueError("Pruning requires a range at or below the durable ACK floor")
    for sequence in range(start, through + 1):
        await _reconcile_sequence(js, state, ledger, sequence, prune=prune)


async def _reconcile_sequence(
    js: JetStreamContext,
    state: StreamState,
    ledger: Ledger,
    sequence: int,
    *,
    prune: bool,
) -> None:
    try:
        event = await _retained_event(js, sequence)
    except (TypeError, ValueError):
        emit({"sequence": sequence, "status": "invalid_event_retained"})
        return
    if event is None:
        emit({"sequence": sequence, "status": "not_retained"})
        return
    try:
        task = _existing_outcome(event, state, ledger)
    except BatchConflictError:
        emit(
            {
                "sequence": sequence,
                "event": event.key,
                "status": "identity_conflict_retained",
            }
        )
        return
    if task is None:
        emit(
            {"sequence": sequence, "event": event.key, "status": "unresolved_retained"}
        )
    elif prune:
        if not await js.delete_msg(STREAM, sequence):
            raise wire.IndeterminateError("Broker did not confirm record deletion")
        emit(
            {
                "sequence": sequence,
                "event": event.key,
                "status": "pruned",
                "outcome": task.state,
            }
        )
    else:
        emit(
            {
                "sequence": sequence,
                "event": event.key,
                "status": "terminal",
                "outcome": task.state,
            }
        )


async def status(js: JetStreamContext, *, clustered: bool = False) -> None:
    """Report retained ingress, pending deliveries and retained max-delivery advisories."""
    stream, consumer = await check_profile(js, clustered=clustered)
    alerts = await js.stream_info(ALERT_STREAM)
    emit(
        {
            "status": "broker",
            "retained": stream.state.messages,
            "retained_bytes": stream.state.bytes,
            "ack_floor": consumer.ack_floor.stream_seq if consumer.ack_floor else 0,
            "pending": consumer.num_pending,
            "ack_pending": consumer.num_ack_pending,
            "exhausted_advisories": alerts.state.messages,
            "oldest_advisory": alerts.state.first_seq,
            "latest_advisory": alerts.state.last_seq,
        }
    )
