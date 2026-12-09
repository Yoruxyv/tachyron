# Copyright (c) 2026 Hans Valerie
"""One-slot remote worker agent using the existing contained spawn engine."""

from __future__ import annotations

import errno
import os
import time
import uuid
from collections.abc import Callable
from contextlib import suppress
from dataclasses import dataclass
from hashlib import file_digest
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event, Thread
from typing import TypeVar

import grpc
from google.protobuf.struct_pb2 import Struct
from google.protobuf.wrappers_pb2 import BytesValue

from tachyron.processing import DatasetManifest, ManifestEntry, TransformConfig
from tachyron.processing.dataset import manifest_digest
from tachyron.processing.models import DEFAULT_LIMITS, ImageOutcome
from tachyron.remote import wire
from tachyron.remote.worker_metrics import RpcMethod, WorkerMetrics
from tachyron.workers import WorkerExecutionError
from tachyron.workers.operational import run_accounted

_Result = TypeVar("_Result")


@dataclass(frozen=True, slots=True)
class Work:
    """Validated description of an immutable image and a single claim."""

    token: str
    size: int
    digest: str
    config: TransformConfig


def _retry(
    call: Callable[[], _Result],
    cancelled: Callable[[], bool],
    metrics: WorkerMetrics | None = None,
    method: RpcMethod | None = None,
) -> _Result:
    last_error: grpc.RpcError | None = None
    for attempt in range(3):
        if cancelled():
            raise wire.IndeterminateError("Worker stopped before result confirmation")
        started = time.monotonic_ns() if metrics is not None else 0
        succeeded = False
        try:
            result = call()
            succeeded = True
            return result
        except grpc.RpcError as error:
            if error.code() not in wire.RETRYABLE:
                raise
            last_error = error
        finally:
            if metrics is not None and method is not None:
                metrics.rpc(
                    method,
                    succeeded=succeeded,
                    elapsed_us=(time.monotonic_ns() - started) // 1000,
                )
        if attempt < 2:
            time.sleep(0.15 * (2**attempt))
    raise wire.IndeterminateError(
        "RPC outcome unconfirmed after bounded retries"
    ) from last_error


class Worker:
    """Bind one authenticated incarnation to a single processing slot."""

    def __init__(
        self,
        channel: grpc.Channel,
        identity: str,
        scratch: Path,
        pipeline: str = wire.PIPELINE,
    ) -> None:
        """Create typed calls on an operator-owned, authenticated channel."""
        self.pipeline = wire.transform(pipeline).pipeline
        base = "/" + wire.SERVICE + "/"

        def unary(method: str) -> grpc.UnaryUnaryMultiCallable[Struct, Struct]:
            return channel.unary_unary(
                base + method,
                request_serializer=Struct.SerializeToString,
                response_deserializer=Struct.FromString,
            )

        self.register = unary("Register")
        self.pull = unary("Pull")
        self.heartbeat = unary("Heartbeat")
        self.fail = unary("Fail")
        self.download: grpc.UnaryStreamMultiCallable[Struct, BytesValue] = (
            channel.unary_stream(
                base + "Download",
                request_serializer=Struct.SerializeToString,
                response_deserializer=BytesValue.FromString,
            )
        )
        self.upload: grpc.StreamUnaryMultiCallable[BytesValue, Struct] = (
            channel.stream_unary(
                base + "Upload",
                request_serializer=BytesValue.SerializeToString,
                response_deserializer=Struct.FromString,
            )
        )
        self.identity, self.scratch = identity, scratch
        self.metrics: WorkerMetrics | None = None

    def _vitals(self) -> dict[str, int]:
        return {} if self.metrics is None else self.metrics.fields()

    def _record_registration(self, incarnation: str) -> None:
        if os.environ.get("TACHYRON_TOPOLOGY_WORKER") != "1":
            return
        path = self.scratch.parent / ".topology-worker"
        temporary = path.with_suffix(".next")
        with suppress(OSError):
            temporary.write_text(f"{self.identity} {incarnation}\n", encoding="ascii")
            temporary.replace(path)

    def run(self, stop: Event) -> None:
        """Pull and process work until the test batch settles or the worker stops."""
        if os.environ.get("TACHYRON_DISTRIBUTED_TELEMETRY") == "1":
            self.metrics = WorkerMetrics()
        incarnation = uuid.uuid4().hex
        registration = wire.record(
            worker=self.identity,
            incarnation=incarnation,
            version=wire.VERSION,
            runtime=wire.runtime(self.pipeline),
            capacity=1,
            **self._vitals(),
        )
        reply = _retry(
            lambda: self.register(
                registration, timeout=wire.CONTROL_TIMEOUT, wait_for_ready=True
            ),
            stop.is_set,
            self.metrics,
            "register",
        )
        wire.number(reply, "version", wire.VERSION, wire.VERSION)
        session = wire.uuid_field(reply, "session")
        self._record_registration(incarnation)
        while not stop.is_set():
            request = wire.record(
                session=session, request=uuid.uuid4().hex, **self._vitals()
            )
            offer = _retry(
                lambda request=request: self.pull(
                    request, timeout=wire.CONTROL_TIMEOUT
                ),
                stop.is_set,
                self.metrics,
                "pull",
            )
            state = wire.text(offer, "state")
            if state == "done":
                return
            if state == "idle":
                stop.wait(0.1)
                continue
            if state != "claimed":
                raise ValueError("Unsupported claim state")
            work = Work(
                wire.uuid_field(offer, "claim"),
                wire.number(offer, "size", 1, wire.MAX_BYTES),
                wire.read_digest(offer),
                wire.transform(
                    self.pipeline,
                    width=wire.number(offer, "width", 1, 4096),
                    height=wire.number(offer, "height", 1, 4096),
                ),
            )
            self._work(session, work, stop)

    def run_continuous(self, stop: Event) -> None:
        """Re-register between independent durable stream event listeners."""
        while not stop.is_set():
            try:
                self.run(stop)
            except wire.IndeterminateError:
                # Each connection is bounded by the ordinary batch retry policy.
                pass
            except grpc.RpcError as error:
                if not (
                    error.code() == grpc.StatusCode.PERMISSION_DENIED
                    and error.details() == "Unknown worker session"
                ):
                    raise
            stop.wait(0.25)

    def _watch(
        self, session: str, work: Work, stop: Event, halt: Event, closed: Event
    ) -> None:
        while not closed.wait(wire.HEARTBEAT_SECONDS):
            if stop.is_set():
                halt.set()
                return
            try:
                request = wire.record(
                    session=session, claim=work.token, available=0, **self._vitals()
                )
                reply = _retry(
                    lambda request=request: self.heartbeat(
                        request, timeout=wire.CONTROL_TIMEOUT
                    ),
                    closed.is_set,
                    self.metrics,
                    "heartbeat",
                )
                state = wire.text(reply, "state")
            except (grpc.RpcError, wire.IndeterminateError, wire.RejectedError):
                if not closed.is_set():
                    halt.set()
                return
            if state not in ("active", "succeeded"):
                halt.set()
                return

    def _work(self, session: str, work: Work, stop: Event) -> None:
        halt, closed = Event(), Event()
        monitor = Thread(target=self._watch, args=(session, work, stop, halt, closed))
        monitor.start()
        try:
            with TemporaryDirectory(dir=self.scratch, prefix="remote-") as attempt:
                self._execute(session, work, Path(attempt), stop, halt)
        finally:
            closed.set()
            monitor.join()
        if halt.is_set() and not stop.is_set():
            raise wire.IndeterminateError("Worker could not confirm claim ownership")

    def _execute(
        self, session: str, work: Work, directory: Path, stop: Event, halt: Event
    ) -> None:
        def cancelled() -> bool:
            return stop.is_set() or halt.is_set()

        try:
            output = self._process(session, work, directory, cancelled)
        except wire.RejectedError as error:
            if error.status == grpc.StatusCode.CANCELLED:
                return
            code = (
                "resource_limit"
                if error.status == grpc.StatusCode.RESOURCE_EXHAUSTED
                else "worker_failed"
            )
        except OSError as error:
            code = (
                "resource_limit"
                if error.errno in (errno.ENOSPC, errno.EDQUOT)
                else "worker_failed"
            )
        except WorkerExecutionError:
            code = "worker_failed"
        else:
            if cancelled():
                return
            if output is not None:
                self._publish(session, work, output, cancelled)
                return
            code = "image_failed"
        if not cancelled():
            request = wire.record(session=session, claim=work.token, code=code)
            _retry(
                lambda: self.fail(request, timeout=wire.CONTROL_TIMEOUT),
                stop.is_set,
                self.metrics,
                "fail",
            )

    def _process(
        self, session: str, work: Work, directory: Path, cancelled: Callable[[], bool]
    ) -> Path | None:
        inputs, output = directory / "input", directory / "output"
        inputs.mkdir()
        output.mkdir()
        entry = ManifestEntry("source.png", work.size, work.digest)
        request = wire.record(session=session, claim=work.token)

        def fetch() -> None:
            stream = self.download(request, timeout=wire.TRANSFER_TIMEOUT)
            frames = (
                self.metrics.frames(iter(stream), "download")
                if self.metrics is not None
                else iter(stream)
            )
            try:
                with wire.stage(
                    frames,
                    inputs,
                    work.size,
                    work.digest,
                    lambda: not cancelled(),
                ) as stage:
                    os.link(stage, inputs / entry.relative_path)
            finally:
                stream.cancel()

        if cancelled():
            return None
        _retry(fetch, cancelled)
        manifest = DatasetManifest(
            inputs, (entry,), manifest_digest((entry,)), DEFAULT_LIMITS
        )
        results: list[ImageOutcome] = []
        if self.metrics is not None:
            self.metrics.count("execution_samples")
        result = run_accounted(
            manifest,
            output,
            work.config,
            1,
            cancelled=cancelled,
            on_outcome=lambda _index, outcome: results.append(outcome),
        )
        if result.error_code:
            raise WorkerExecutionError("Remote processing pool failed")
        if results and results[0].output_name is not None:
            return output / results[0].output_name
        return None

    def _publish(
        self, session: str, work: Work, path: Path, cancelled: Callable[[], bool]
    ) -> None:
        with path.open("rb") as stream:
            digest = file_digest(stream, "sha256").hexdigest()
        metadata = (
            ("session", session),
            ("claim", work.token),
            ("size", str(path.stat().st_size)),
            ("sha256", digest),
        )

        def submit() -> Struct:
            frames = wire.chunks(path, lambda: not cancelled())
            measured = (
                self.metrics.frames(frames, "upload")
                if self.metrics is not None
                else frames
            )
            try:
                return self.upload(
                    measured, timeout=wire.TRANSFER_TIMEOUT, metadata=metadata
                )
            finally:
                measured.close()
                frames.close()

        reply = _retry(submit, cancelled)
        if (
            wire.text(reply, "state") != "succeeded"
            or wire.read_digest(reply) != digest
        ):
            raise wire.IndeterminateError(
                "Output receipt differs from the submitted candidate"
            )
