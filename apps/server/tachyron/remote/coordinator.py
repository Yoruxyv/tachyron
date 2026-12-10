# Copyright (c) 2026 Hans Valerie
"""TLS-bound transport and one transient, operator-admitted batch."""

import errno
import os
import time
import uuid
from collections import deque
from collections.abc import Callable, Generator, Iterator, Mapping, Sequence
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from dataclasses import dataclass, field
from hashlib import sha256
from pathlib import Path
from threading import Event, RLock
from typing import Never, Protocol, cast

import grpc
from google.protobuf.struct_pb2 import Struct
from google.protobuf.wrappers_pb2 import BytesValue

from tachyron.processing import (
    DatasetManifest,
    ManifestEntry,
    TransformConfig,
    prepare_run,
)
from tachyron.processing.dataset import read_input
from tachyron.processing.processor import output_filename
from tachyron.remote import wire
from tachyron.remote.output import validate_output
from tachyron.remote.worker_metrics import RPC_FIELDS

_FAILURES = frozenset(("image_failed", "worker_failed", "resource_limit", "cancelled"))
_VITAL_FIELDS = (
    "rss_bytes",
    "cpu_core_milli_percent",
    "interval_us",
    "execution_samples",
    "rpc_samples",
    "rpc_elapsed_us",
    "transfer_bytes",
    "transfer_elapsed_us",
    "download_bytes",
    "download_elapsed_us",
    "upload_bytes",
    "upload_elapsed_us",
    "cpu_limit_milli_cores",
    "memory_limit_bytes",
    *RPC_FIELDS,
)


@dataclass(slots=True)
class Claim:
    """A single scoped attempt, retained to reconcile duplicate replies."""

    entry: ManifestEntry
    token: str
    worker: str
    session: str
    expires: float
    state: str = "active"
    digest: str = ""
    size: int = 0
    reserved: int = 0
    attempt: int = 0
    incarnation: str = ""


@dataclass(slots=True)
class Session:
    """Validated worker incarnation and bounded idempotent pull history."""

    incarnation: str
    token: str
    requests: dict[str, Claim] = field(default_factory=dict[str, Claim])
    claim: Claim | None = None
    last_contact: float = field(default_factory=time.monotonic)
    last_heartbeat: float | None = None
    metrics: dict[str, int] = field(default_factory=dict[str, int])

    def observe(self, request: Struct) -> None:
        """Record optional bounded measurements from this authenticated session."""
        self.last_contact = time.monotonic()
        values = {
            name: wire.number(request, name, 0, 2**53 - 1)
            for name in _VITAL_FIELDS
            if name in request.fields
        }
        if values:
            self.metrics = values


def _abort(context: grpc.ServicerContext, error: wire.RejectedError) -> Never:
    context.abort(error.status, str(error))


def _deadline(context: grpc.ServicerContext, maximum: float) -> None:
    remaining = context.time_remaining()
    if remaining is None or remaining > maximum:
        raise wire.RejectedError(
            grpc.StatusCode.INVALID_ARGUMENT, "A bounded RPC deadline is required"
        )
    if remaining <= 0:
        raise wire.RejectedError(
            grpc.StatusCode.DEADLINE_EXCEEDED, "RPC deadline elapsed"
        )


class _ServerStop(Protocol):
    """The typeshed server stop signature omits the grace period type."""

    def stop(self, grace: float) -> Event:
        """Return an event set once the server finishes stopping."""
        ...


def _io_failure(error: OSError) -> wire.RejectedError:
    if error.errno in (errno.ENOSPC, errno.EDQUOT):
        return wire.RejectedError(
            grpc.StatusCode.RESOURCE_EXHAUSTED, "Staging disk is full"
        )
    return wire.RejectedError(grpc.StatusCode.INTERNAL, "Staging I/O failed")


class Batch:
    """Own an immutable input snapshot and bounded, in-memory result state.

    The caller supplies exclusive local scratch. State and retry receipts live
    only as long as this instance. A timed-out claim is never remotely reassigned.
    """

    def __init__(
        self,
        manifest: DatasetManifest,
        config: TransformConfig,
        scratch: Path,
        output: Path,
        workers: Mapping[str, str],
    ) -> None:
        """Freeze verified inputs before the listener accepts worker requests."""
        self._initialize(manifest, config, scratch, output, workers)
        for entry in manifest.entries:
            data = read_input(manifest.root, entry.relative_path, manifest.limits)
            if (
                len(data) != entry.size_bytes
                or sha256(data).hexdigest() != entry.sha256
            ):
                raise ValueError("Dataset changed during remote input staging")
            blob = self.inputs / entry.sha256
            if not blob.exists():
                with blob.open("xb") as stream:
                    stream.write(data)
        self.output = prepare_run(manifest, output, config)

    def _initialize(
        self,
        manifest: DatasetManifest,
        config: TransformConfig,
        inputs: Path,
        output: Path,
        workers: Mapping[str, str],
    ) -> None:
        if (
            not 1 <= len(workers) <= wire.MAX_WORKERS
            or any(not wire.DIGEST.fullmatch(pin) for pin in workers.values())
            or len(set(workers.values())) != len(workers)
            or any(not name or len(name) > 128 for name in workers)
        ):
            raise ValueError(
                "Configure 1-8 distinct worker identities and certificate pins"
            )
        wire.transform(config.pipeline, config.width, config.height)
        manifest.limits.check_output(config, len(manifest.entries))
        self.inputs = inputs
        self.output = output
        self.workers = dict(workers)
        self.config = config
        self.limit = manifest.limits.max_total_bytes
        self.pending = deque(manifest.entries)
        self.claims: dict[str, Claim] = {}
        self.sessions: dict[str, Session] = {}
        self.results: dict[str, tuple[str, str]] = {}
        self.spool_bytes = 0
        self.lock = RLock()
        self.cancelled = False

    def _assign(self, worker: str, session: Session) -> Claim:
        return Claim(
            self.pending.popleft(),
            uuid.uuid4().hex,
            worker,
            session.token,
            time.monotonic() + wire.ATTEMPT_SECONDS,
        )

    def _renew(self, _claim: Claim) -> None:
        # Transient claims keep their original deadline.
        return

    def _worker(self, context: grpc.ServicerContext) -> str:
        # gRPC supplies a sequence of peer certificate bytes for each auth property.
        auth = cast("Mapping[str, Sequence[bytes]]", context.auth_context())
        certs = auth.get("x509_pem_cert", ())
        if len(certs) == 1:
            pin = wire.fingerprint(certs[0])
            for name, expected in self.workers.items():
                if pin == expected:
                    return name
        raise wire.RejectedError(
            grpc.StatusCode.PERMISSION_DENIED, "Worker certificate is not enrolled"
        )

    def _session(self, worker: str, token: str) -> Session:
        session = self.sessions.get(worker)
        if session is None or session.token != token:
            raise wire.RejectedError(
                grpc.StatusCode.PERMISSION_DENIED, "Unknown worker session"
            )
        return session

    def _settle(
        self, claim: Claim, state: str, digest: str = "", size: int = 0
    ) -> None:
        claim.state = state
        claim.digest = digest
        claim.size = size
        self.results[claim.entry.relative_path] = (state, claim.worker)

    def _expire(self) -> None:
        for session in self.sessions.values():
            claim = session.claim
            if claim and claim.state == "active" and time.monotonic() >= claim.expires:
                self._settle(claim, "indeterminate")

    def done(self) -> bool:
        """Expire outstanding claims and indicate that none remains eligible."""
        with self.lock:
            self._expire()
            return not self.pending and all(
                session.claim is None or session.claim.state != "active"
                for session in self.sessions.values()
            )

    def cancel(self) -> None:
        """Fence active claims and account for work that was never assigned."""
        with self.lock:
            self.cancelled = True
            while self.pending:
                self.results[self.pending.popleft().relative_path] = ("cancelled", "")
            for session in self.sessions.values():
                claim = session.claim
                if claim and claim.state == "active":
                    self._settle(claim, "indeterminate")

    def register(self, request: Struct, context: grpc.ServicerContext) -> Struct:
        """Validate protocol, identity, runtime and one-slot worker capacity."""
        worker = self._worker(context)
        incarnation = wire.uuid_field(request, "incarnation")
        version = wire.number(request, "version", 0, 65535)
        if worker != wire.text(request, "worker"):
            raise wire.RejectedError(
                grpc.StatusCode.PERMISSION_DENIED,
                "Worker name differs from certificate binding",
            )
        if version != wire.VERSION or wire.text(request, "runtime") != wire.runtime(
            self.config.pipeline
        ):
            raise wire.RejectedError(
                grpc.StatusCode.FAILED_PRECONDITION, "Unsupported protocol or runtime"
            )
        wire.number(request, "capacity", 1, 1)
        with self.lock:
            self._expire()
            current = self.sessions.get(worker)
            if current and current.incarnation == incarnation:
                current.observe(request)
                return wire.record(session=current.token, version=wire.VERSION)
            if current and current.claim and current.claim.state == "active":
                raise wire.RejectedError(
                    grpc.StatusCode.FAILED_PRECONDITION,
                    "Worker already owns an active claim",
                )
            session = Session(incarnation, uuid.uuid4().hex)
            session.observe(request)
            self.sessions[worker] = session
            return wire.record(session=session.token, version=wire.VERSION)

    def _offer(self, claim: Claim) -> Struct:
        return wire.record(
            state="claimed",
            claim=claim.token,
            size=claim.entry.size_bytes,
            sha256=claim.entry.sha256,
            width=self.config.width,
            height=self.config.height,
        )

    def pull(self, request: Struct, context: grpc.ServicerContext) -> Struct:
        """Offer at most one live claim per authenticated worker."""
        worker = self._worker(context)
        token = wire.uuid_field(request, "session")
        request_id = wire.uuid_field(request, "request")
        with self.lock:
            session = self._session(worker, token)
            session.observe(request)
            self._expire()
            previous = session.requests.get(request_id)
            if previous is not None:
                if previous.state == "active":
                    return self._offer(previous)
                return wire.record(state="done" if self.done() else "idle")
            current = session.claim
            if current and current.state == "active":
                raise wire.RejectedError(
                    grpc.StatusCode.FAILED_PRECONDITION, "Worker slot is occupied"
                )
            if not self.pending:
                return wire.record(state="done" if self.done() else "idle")
            claim = self._assign(worker, session)
            self.claims[claim.token] = claim
            session.requests[request_id] = claim
            session.claim = claim
            return self._offer(claim)

    def heartbeat(self, request: Struct, context: grpc.ServicerContext) -> Struct:
        """Confirm current capacity and report revocation or renewal."""
        worker = self._worker(context)
        token = wire.uuid_field(request, "session")
        key = wire.uuid_field(request, "claim")
        wire.number(request, "available", 0, 0)
        with self.lock:
            session = self._session(worker, token)
            self._expire()
            claim = self._claim(worker, token, key)
            session.observe(request)
            session.last_heartbeat = session.last_contact
            if claim.state == "active":
                self._renew(claim)
            return wire.record(state=claim.state)

    def _claim(self, worker: str, token: str, key: str) -> Claim:
        self._session(worker, token)
        claim = self.claims.get(key)
        if claim is None or claim.worker != worker or claim.session != token:
            raise wire.RejectedError(
                grpc.StatusCode.PERMISSION_DENIED, "Claim is outside this session"
            )
        return claim

    def _active(self, claim: Claim) -> None:
        self._expire()
        if claim.state != "active":
            raise wire.RejectedError(
                grpc.StatusCode.FAILED_PRECONDITION, "Claim is no longer active"
            )

    def download(
        self, request: Struct, context: grpc.ServicerContext
    ) -> Iterator[BytesValue]:
        """Stream only the input attached to this claim, from private scratch."""
        worker = self._worker(context)
        with self.lock:
            claim = self._claim(
                worker,
                wire.uuid_field(request, "session"),
                wire.uuid_field(request, "claim"),
            )
            self._active(claim)
        for frame in wire.chunks(self.inputs / claim.entry.sha256, context.is_active):
            with self.lock:
                self._active(claim)
            yield frame

    def _reserve(self, claim: Claim, size: int, digest: str) -> Struct | None:
        if claim.state == "succeeded":
            if (digest, size) != (claim.digest, claim.size):
                raise wire.RejectedError(
                    grpc.StatusCode.ALREADY_EXISTS,
                    "Result conflicts with accepted output",
                )
            return wire.record(state="succeeded", sha256=digest)
        self._active(claim)
        if claim.reserved:
            raise wire.RejectedError(
                grpc.StatusCode.ABORTED, "Transfer already in progress"
            )
        if self.spool_bytes + size > self.limit:
            raise wire.RejectedError(
                grpc.StatusCode.RESOURCE_EXHAUSTED, "Batch spool byte limit exceeded"
            )
        self.spool_bytes += size
        claim.reserved = size
        return None

    def upload(
        self, frames: Iterator[BytesValue], context: grpc.ServicerContext
    ) -> Struct:
        """Verify a candidate before exposing one immutable result per claim."""
        worker = self._worker(context)
        metadata = context.invocation_metadata() or ()
        fields: dict[str, str] = {}
        for key, value in metadata:
            if key in ("session", "claim", "size", "sha256"):
                if key in fields or not isinstance(value, str):
                    raise wire.RejectedError(
                        grpc.StatusCode.INVALID_ARGUMENT,
                        "Repeated or nontext transfer field",
                    )
                fields[key] = value
        envelope = wire.record(**fields)
        token, key = (
            wire.uuid_field(envelope, "session"),
            wire.uuid_field(envelope, "claim"),
        )
        digest = wire.read_digest(envelope)
        size_text = wire.text(envelope, "size", limit=9)
        if (
            not size_text.isascii()
            or not size_text.isdecimal()
            or not 1 <= int(size_text) <= wire.output_limit(self.config)
        ):
            raise wire.RejectedError(
                grpc.StatusCode.RESOURCE_EXHAUSTED, "Output byte limit exceeded"
            )
        size = int(size_text)
        with self.lock:
            claim = self._claim(worker, token, key)
            receipt = self._reserve(claim, size, digest)
            if receipt is not None:
                return receipt
        try:
            with wire.stage(
                frames, self.output, size, digest, context.is_active
            ) as candidate:
                self._publish(claim, candidate, size, digest, context)
            return wire.record(state="succeeded", sha256=digest)
        finally:
            with self.lock:
                if claim.state != "succeeded":
                    self.spool_bytes -= size
                claim.reserved = 0

    def _publish(
        self,
        claim: Claim,
        candidate: Path,
        size: int,
        digest: str,
        context: grpc.ServicerContext,
    ) -> None:
        validate_output(candidate, self.config)
        with self.lock:
            self._active(claim)
            if not context.is_active():
                raise wire.RejectedError(
                    grpc.StatusCode.CANCELLED, "Upload cancelled before publication"
                )
            os.link(candidate, self.output / output_filename(claim.entry.relative_path))
            self._settle(claim, "succeeded", digest, size)

    def fail(self, request: Struct, context: grpc.ServicerContext) -> Struct:
        """Accept an explicit, allowlisted failure once, with replayable acknowledgement."""
        worker = self._worker(context)
        token, key = (
            wire.uuid_field(request, "session"),
            wire.uuid_field(request, "claim"),
        )
        code = wire.text(request, "code")
        if code not in _FAILURES:
            raise wire.RejectedError(
                grpc.StatusCode.INVALID_ARGUMENT, "Unsupported failure code"
            )
        with self.lock:
            claim = self._claim(worker, token, key)
            if claim.state != code:
                self._active(claim)
                if claim.reserved:
                    raise wire.RejectedError(
                        grpc.StatusCode.ABORTED, "Transfer already in progress"
                    )
                self._settle(claim, code)
            return wire.record(state=claim.state)


def _unary(
    method: Callable[[Struct, grpc.ServicerContext], Struct],
) -> Callable[[Struct, grpc.ServicerContext], Struct]:
    def invoke(request: Struct, context: grpc.ServicerContext) -> Struct:
        try:
            _deadline(context, wire.CONTROL_TIMEOUT + 1)
            return method(request, context)
        except wire.RejectedError as error:
            _abort(context, error)
        except wire.IndeterminateError:
            context.abort(
                grpc.StatusCode.UNAVAILABLE, "Batch ownership is indeterminate"
            )
        except OSError as error:
            _abort(context, _io_failure(error))

    return invoke


@contextmanager
def listener(
    batch: Batch,
    address: str,
    credentials: grpc.ServerCredentials,
    *,
    rpc_limit: int | None = None,
) -> Generator[int]:
    """Bind and start the separate mTLS listener, or release its executor on failure."""

    def download(
        request: Struct, context: grpc.ServicerContext
    ) -> Iterator[BytesValue]:
        try:
            _deadline(context, wire.TRANSFER_TIMEOUT + 1)
            yield from batch.download(request, context)
        except wire.RejectedError as error:
            _abort(context, error)
        except wire.IndeterminateError:
            context.abort(
                grpc.StatusCode.UNAVAILABLE, "Batch ownership is indeterminate"
            )
        except OSError as error:
            _abort(context, _io_failure(error))

    def upload(frames: Iterator[BytesValue], context: grpc.ServicerContext) -> Struct:
        try:
            _deadline(context, wire.TRANSFER_TIMEOUT + 1)
            return batch.upload(frames, context)
        except wire.RejectedError as error:
            _abort(context, error)
        except wire.IndeterminateError:
            context.abort(
                grpc.StatusCode.UNAVAILABLE, "Batch ownership is indeterminate"
            )
        except OSError as error:
            _abort(context, _io_failure(error))

    handlers: dict[
        str,
        grpc.RpcMethodHandler[Struct, Struct]
        | grpc.RpcMethodHandler[Struct, BytesValue]
        | grpc.RpcMethodHandler[BytesValue, Struct],
    ] = {
        name: grpc.unary_unary_rpc_method_handler(
            _unary(method),
            request_deserializer=Struct.FromString,
            response_serializer=Struct.SerializeToString,
        )
        for name, method in (
            ("Register", batch.register),
            ("Pull", batch.pull),
            ("Heartbeat", batch.heartbeat),
            ("Fail", batch.fail),
        )
    }
    handlers["Download"] = grpc.unary_stream_rpc_method_handler(
        download,
        request_deserializer=Struct.FromString,
        response_serializer=BytesValue.SerializeToString,
    )
    handlers["Upload"] = grpc.stream_unary_rpc_method_handler(
        upload,
        request_deserializer=BytesValue.FromString,
        response_serializer=Struct.SerializeToString,
    )
    concurrent = rpc_limit if rpc_limit is not None else 3 * wire.MAX_WORKERS
    options = (
        wire.OPTIONS if rpc_limit is None else (*wire.OPTIONS, ("grpc.so_reuseport", 0))
    )
    with ThreadPoolExecutor(max_workers=concurrent) as executor:
        server = grpc.server(
            executor, options=options, maximum_concurrent_rpcs=concurrent
        )
        server.add_generic_rpc_handlers(
            (grpc.method_handlers_generic_handler(wire.SERVICE, handlers),)
        )
        try:
            port = server.add_secure_port(address, credentials)
            if port == 0:
                raise OSError("Could not bind worker listener")
            server.start()
            yield port
        finally:
            cast("_ServerStop", server).stop(2).wait()
