# Copyright (c) 2026 Hans Valerie
"""Single-slot operator control over the existing fenced execution paths."""

import asyncio
import platform
from dataclasses import asdict
from hashlib import sha256
from os import getenv
from pathlib import Path
from secrets import compare_digest
from threading import Event, Lock, Thread
from time import monotonic
from typing import Literal, Self
from uuid import UUID

import grpc
from nats.errors import Error as NATSError
from nats.js import JetStreamContext
from pydantic import BaseModel, ConfigDict, Field, model_validator

from tachyron.distributed.backlog import audit_backlog
from tachyron.distributed.contracts import PublishRequest
from tachyron.distributed.dashboard_grant import DashboardGrant, read_operator_token
from tachyron.distributed.observations import Observations, RunState
from tachyron.distributed.provenance import deployment_identity
from tachyron.distributed.retention import Retention
from tachyron.distributed.stream_observations import OfferObservation
from tachyron.processing import ProcessingError, TransformConfig, build_manifest
from tachyron.remote import wire
from tachyron.remote.__main__ import _pins
from tachyron.remote.coordinator import listener
from tachyron.remote.durable import DurableBatch
from tachyron.remote.ledger import connect
from tachyron.remote.storage import own_directory, own_volume
from tachyron.remote.stream.broker import (
    ALERT_STREAM,
    CAPACITY_REFUSAL,
    check_profile,
    dial,
    publish,
)
from tachyron.remote.stream.consumer import StreamState, Workers, consume
from tachyron.remote.stream.events import TOKEN, StagedIdentityConflictError, stage


class BrokerConfig(BaseModel):
    """Operator-only broker connection and producer input allowlist."""

    model_config = ConfigDict(extra="forbid")
    server: str = "nats://broker:4222"
    consumer_password: Path
    producer: str
    producer_password: Path
    outbox: Path
    inputs: dict[str, Path] = Field(max_length=32)


class PreviewConfig(BaseModel):
    """Select one private deployment and bind its stable workload inputs."""

    model_config = ConfigDict(extra="forbid")
    mode: Literal["batch", "stream"]
    state: Path
    cassandra: list[str] = Field(min_length=1, max_length=4)
    tls: Path
    operator_token_file: Path
    listen: str = "127.0.0.1:5443"
    timeout: int = Field(default=330, ge=1, le=3600)
    batch_id: UUID | None = None
    dataset: Path | None = None
    broker: BrokerConfig | None = None
    prometheus: bool = False

    @model_validator(mode="after")
    def validate_mode(self) -> Self:
        """Require the mode's transport and forbid incompatible configuration."""
        if self.mode == "batch":
            if self.batch_id is None or self.broker is not None:
                raise ValueError("Batch preview requires a stable batch ID")
        elif (
            self.broker is None or self.batch_id is not None or self.dataset is not None
        ):
            raise ValueError("Stream preview requires a broker configuration")
        if self.broker is not None and (
            not TOKEN.fullmatch(self.broker.producer)
            or any(not TOKEN.fullmatch(key) for key in self.broker.inputs)
        ):
            raise ValueError("Invalid producer account or input identifier")
        return self


async def _broker_reading(js: JetStreamContext) -> dict[str, int | None]:
    stream, consumer = await check_profile(js)
    try:
        advisories = (await js.stream_info(ALERT_STREAM)).state.messages
    except NATSError:
        advisories = None
    floor, delivered = consumer.ack_floor, consumer.delivered
    return {
        "retained": stream.state.messages,
        "retained_bytes": stream.state.bytes,
        "pending": consumer.num_pending,
        "ack_pending": consumer.num_ack_pending,
        "exhausted_advisories": advisories,
        "first_sequence": stream.state.first_seq,
        "last_sequence": stream.state.last_seq,
        "ack_floor": None if floor is None else floor.stream_seq,
        "delivered_sequence": None if delivered is None else delivered.stream_seq,
        "delivered_consumer_sequence": None
        if delivered is None
        else delivered.consumer_seq,
        "redelivered_pending": consumer.num_redelivered,
        "limit_records": stream.config.max_msgs,
        "limit_bytes": stream.config.max_bytes,
        "limit_ack_pending": consumer.config.max_ack_pending,
        "limit_deliveries": consumer.config.max_deliver,
    }


class Preview:
    """Own one running preview thread and its bounded observation window."""

    def __init__(self, config: PreviewConfig) -> None:
        self.config = config
        self.topology_project = getenv("TACHYRON_TOPOLOGY_PROJECT")
        self.operator_key = sha256(
            read_operator_token(config.operator_token_file)
        ).digest()
        self.dashboard_grant = DashboardGrant()
        folder = config.tls
        credentials = grpc.ssl_server_credentials(
            [((folder / "key.pem").read_bytes(), (folder / "cert.pem").read_bytes())],
            (folder / "ca.pem").read_bytes(),
            require_client_auth=True,
        )
        self.workers = Workers(
            config.listen, credentials, _pins(folder / "allow.json"), config.timeout
        )
        self.obs = Observations(
            config.mode,
            tuple(self.workers.pins),
            deployment_identity(config.state, config.mode),
        )
        self.thread: Thread | None = None
        self.stop = Event()
        self.cancel = Event()
        self.publish_slot = Lock()
        self.closed = False
        self.retention: Retention | None = None

    def enable_retention(self, root: Path, protected: tuple[Path, ...]) -> None:
        """Start opt-in history separately from the workload owner."""
        paths = (
            *protected,
            self.config.state,
            self.config.tls,
            self.config.operator_token_file,
        )
        if self.config.dataset is not None:
            paths = (*paths, self.config.dataset)
        if self.config.broker is not None:
            paths = (
                *paths,
                self.config.broker.outbox,
                self.config.broker.consumer_password,
                self.config.broker.producer_password,
                *self.config.broker.inputs.values(),
            )
        self.retention = Retention(root, self.config.state, self.obs, paths)

    def authorized(self, authorization: str) -> bool:
        """Authenticate one operator capability without returning or logging it."""
        scheme, separator, token = authorization.partition(" ")
        return (
            scheme.lower() == "bearer"
            and bool(separator)
            and 32 <= len(token) <= 128
            and compare_digest(sha256(token.encode()).digest(), self.operator_key)
        )

    @classmethod
    def from_file(cls, path: Path) -> Self:
        """Load only the bounded operator configuration."""
        if (
            platform.system() != "Linux"
            or platform.machine() != "x86_64"
            or platform.python_version_tuple()[:2] != ("3", "13")
        ):
            raise ValueError(
                "Distributed observability requires Linux x86-64 with Python 3.13"
            )
        with path.open("rb") as config:
            raw = config.read(16385)
        if len(raw) > 16384:
            raise ValueError("Distributed configuration exceeds its byte limit")
        return cls(PreviewConfig.model_validate_json(raw))

    def start(self) -> bool:
        """Accept one operator start or resume request."""
        with self.obs.lock:
            if self.closed or (self.thread is not None and self.thread.is_alive()):
                return False
            self.stop.clear()
            self.cancel.clear()
            self.obs.state = "starting"
            if self.config.mode == "batch":
                self.obs.batch_requested = monotonic() - self.obs.started
            self.thread = Thread(target=self._run, name="distributed-preview")
            self.thread.start()
            return True

    def stop_work(self) -> bool:
        """Request fenced cancellation for batch or a clean pause for stream."""
        with self.obs.lock:
            if self.obs.state not in ("starting", "running"):
                return False
            self.obs.state = "stopping"
            self.cancel.set()
            self.stop.set()
            return True

    def close(self) -> None:
        """Release the owner after its work and transport calls settle."""
        with self.obs.lock:
            self.closed = True
            self.stop.set()
            thread = self.thread
        if thread is not None:
            thread.join()
        with self.publish_slot:
            pass
        if self.retention is not None:
            self.retention.close()

    def start_audit(self) -> bool:
        """Audit only while the consumer is stopped, using the same ownership lock."""
        with self.obs.lock:
            broker = self.config.broker
            if (
                self.closed
                or broker is None
                or (self.thread is not None and self.thread.is_alive())
            ):
                return False
            self.stop.clear()
            self.obs.backlog_audit = {"status": "running", "logical_backlog": None}
            self.thread = Thread(
                target=self._audit, args=(broker,), name="distributed-backlog-audit"
            )
            self.thread.start()
            return True

    def _audit(self, broker: BrokerConfig) -> None:
        result: dict[str, object]
        try:
            with (
                own_directory(self.config.state) as root,
                connect(self.config.cassandra) as ledger,
            ):
                result = asyncio.run(
                    audit_backlog(
                        broker.server,
                        broker.consumer_password,
                        StreamState.open(root),
                        ledger,
                        self.obs.started,
                        self.stop.is_set,
                    )
                )
        except (OSError, ValueError, wire.IndeterminateError, NATSError):
            result = {"status": "indeterminate", "logical_backlog": None}
        with self.obs.lock:
            self.obs.backlog_audit = result

    def _running(self) -> None:
        with self.obs.lock:
            if not self.stop.is_set():
                self.obs.state = "running"

    def _run(self) -> None:
        state: RunState = "unavailable"
        try:
            if self.config.mode == "batch":
                self._batch()
            else:
                asyncio.run(self._stream())
        except (wire.IndeterminateError, NATSError):
            state = "indeterminate"
        except (OSError, ValueError, ProcessingError, grpc.RpcError):
            state = "unavailable"
        else:
            state = "stopped" if self.stop.is_set() else "completed"
        finally:
            if self.config.mode == "batch":
                self.obs.batch_finished(verified=state == "completed")
            with self.obs.lock:
                self.obs.state = state

    def _batch(self) -> None:
        cfg = self.config
        if cfg.batch_id is None:
            raise ValueError("Missing batch identity")
        with own_volume(cfg.state) as volume, connect(cfg.cassandra) as ledger:
            manifest = None
            if not volume.sealed and cfg.dataset is not None:
                manifest = build_manifest(cfg.dataset)
            batch = DurableBatch(
                ledger,
                volume,
                cfg.batch_id.hex,
                manifest,
                TransformConfig(),
                self.workers.pins,
                on_transition=self.obs.transition,
                on_stale_upload=self.obs.stale_upload,
            )
            self._running()
            if not batch.done():
                self.obs.release(batch)
                with listener(batch, self.workers.address, self.workers.credentials):
                    self._wait_batch(batch)
            self.obs.observe(batch)

    def _wait_batch(self, batch: DurableBatch) -> None:
        deadline = monotonic() + self.workers.timeout
        sample_at = 0.0
        while not batch.done():
            if self.stop.wait(0.1) or monotonic() >= deadline:
                if self.cancel.is_set() or monotonic() >= deadline:
                    batch.cancel()
                return
            if monotonic() >= sample_at:
                self._sample_batch(batch)
                sample_at = monotonic() + 1

    def _sample_batch(self, batch: DurableBatch) -> None:
        # A single-partition probe is evidence for status, never an ownership decision.
        try:
            batch.ledger.read_task(batch.batch, 0)
        except wire.IndeterminateError:
            self.obs.unconfirmed_read()
        else:
            self.obs.observe(batch)

    async def _stream(self) -> None:
        config = self.config.broker
        if config is None:
            raise ValueError("Missing broker settings")
        try:
            nc = await dial(config.server, "consumer", config.consumer_password)
        except (NATSError, OSError):
            self.obs.broker_sample(None)
            raise
        async with nc:
            js = JetStreamContext(nc, timeout=2)
            with (
                own_directory(self.config.state) as root,
                connect(self.config.cassandra) as ledger,
            ):
                state = StreamState.open(root)
                self._running()
                watch = asyncio.create_task(self._broker_watch(js))
                try:
                    await consume(js, state, ledger, self.workers, self.stop, self.obs)
                finally:
                    watch.cancel()
                    await asyncio.gather(watch, return_exceptions=True)
                    if not nc.is_connected:
                        self.obs.broker_sample(None)

    async def _broker_watch(self, js: JetStreamContext) -> None:
        while not self.stop.is_set():
            try:
                sample = await _broker_reading(js)
            except (NATSError, OSError, ValueError):
                sample = None
            self.obs.broker_sample(sample)
            await asyncio.sleep(2)

    async def offer(self, request: PublishRequest) -> dict[str, object]:
        """Reuse D4 immutable outbox semantics for a single scoped producer."""
        broker = self.config.broker
        if broker is None:
            raise ValueError("Stream publishing is unavailable")
        image = (
            broker.inputs.get(request.input_id)
            if request.input_id is not None
            else None
        )
        if image is None and request.input_id is not None:
            raise ValueError("Unknown input")
        with self.obs.lock:
            if self.closed or not self.publish_slot.acquire(blocking=False):
                self.obs.stream_event(
                    OfferObservation(
                        None, request.generation, request.replay, "producer_busy"
                    )
                )
                raise BlockingIOError("Producer slot is unavailable")
        started = monotonic() - self.obs.started
        self.obs.stream_event(
            OfferObservation(None, request.generation, request.replay, "offered")
        )
        try:
            return await self._offer(broker, request, image, started)
        except StagedIdentityConflictError:
            self.obs.stream_event(
                OfferObservation(
                    None, request.generation, request.replay, "identity_conflict"
                )
            )
            raise
        except (NATSError, OSError):
            self.obs.record_offer("", started, "indeterminate", first=False)
            self.obs.stream_event(
                OfferObservation(
                    None, request.generation, request.replay, "indeterminate"
                )
            )
            return {
                "status": "indeterminate",
                "detail": "Broker or outbox unavailable",
                "sequence": None,
            }
        finally:
            self.publish_slot.release()

    async def _offer(
        self,
        broker: BrokerConfig,
        request: PublishRequest,
        image: Path | None,
        started: float,
    ) -> dict[str, object]:
        first = False

        def confirm(key: str) -> None:
            nonlocal first
            first = True
            self.obs.ingress(key)

        with own_directory(broker.outbox) as root:
            event = stage(
                root, broker.producer, request.event_id, request.generation, image
            )
            async with await dial(
                broker.server, broker.producer, broker.producer_password
            ) as nc:
                receipt = await publish(
                    JetStreamContext(nc, timeout=2),
                    root,
                    event,
                    replay=request.replay,
                    on_accept=confirm,
                )
        self.obs.record_offer(event.key, started, receipt.status, first=first)
        status = (
            "capacity_refused" if receipt.detail == CAPACITY_REFUSAL else receipt.status
        )
        self.obs.stream_event(
            OfferObservation(
                event.key,
                event.generation,
                request.replay,
                status,
                receipt.sequence,
                first,
            )
        )
        return {"event": event.key, "digest": event.digest, **asdict(receipt)}
