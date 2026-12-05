# Copyright (c) 2026 Hans Valerie
"""One-slot remote worker agent using the existing contained spawn engine."""

from __future__ import annotations

import errno
import os
import time
import uuid
from collections.abc import Callable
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


def _retry(call: Callable[[], _Result], cancelled: Callable[[], bool]) -> _Result:
    last_error: grpc.RpcError | None = None
    for attempt in range(3):
        if cancelled():
            raise wire.IndeterminateError("Worker stopped before result confirmation")
        try:
            return call()
        except grpc.RpcError as error:
            if error.code() not in wire.RETRYABLE:
                raise
            last_error = error
        if attempt < 2:
            time.sleep(0.15 * (2**attempt))
    raise wire.IndeterminateError(
        "RPC outcome unconfirmed after bounded retries"
    ) from last_error


class Worker:
    """Bind one authenticated incarnation to a single processing slot."""

    def __init__(self, channel: grpc.Channel, identity: str, scratch: Path) -> None:
        """Create typed calls on an operator-owned, authenticated channel."""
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

    def run(self, stop: Event) -> None:
        """Pull and process work until the test batch settles or the worker stops."""
        registration = wire.record(
            worker=self.identity,
            incarnation=uuid.uuid4().hex,
            version=wire.VERSION,
            runtime=wire.runtime(),
            capacity=1,
        )
        reply = _retry(
            lambda: self.register(
                registration, timeout=wire.CONTROL_TIMEOUT, wait_for_ready=True
            ),
            stop.is_set,
        )
        wire.number(reply, "version", wire.VERSION, wire.VERSION)
        session = wire.uuid_field(reply, "session")
        while not stop.is_set():
            request = wire.record(session=session, request=uuid.uuid4().hex)
            offer = _retry(
                lambda request=request: self.pull(
                    request, timeout=wire.CONTROL_TIMEOUT
                ),
                stop.is_set,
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
                TransformConfig(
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
        request = wire.record(session=session, claim=work.token, available=0)
        while not closed.wait(wire.HEARTBEAT_SECONDS):
            if stop.is_set():
                halt.set()
                return
            try:
                reply = _retry(
                    lambda: self.heartbeat(request, timeout=wire.CONTROL_TIMEOUT),
                    closed.is_set,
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
                lambda: self.fail(request, timeout=wire.CONTROL_TIMEOUT), stop.is_set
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
            try:
                with wire.stage(
                    iter(stream),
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
            try:
                return self.upload(
                    frames, timeout=wire.TRANSFER_TIMEOUT, metadata=metadata
                )
            finally:
                frames.close()

        reply = _retry(submit, cancelled)
        if (
            wire.text(reply, "state") != "succeeded"
            or wire.read_digest(reply) != digest
        ):
            raise wire.IndeterminateError(
                "Output receipt differs from the submitted candidate"
            )
