# Copyright (c) 2026 Hans Valerie
"""Linux integration evidence for the opt-in remote worker contract."""

from __future__ import annotations

import errno
import os
import shutil
import sys
import time
import uuid
from collections.abc import Callable, Generator, Iterator
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from hashlib import sha256
from io import BytesIO
from pathlib import Path
from threading import Barrier, Event
from typing import Protocol, cast

import grpc
import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID
from google.protobuf.struct_pb2 import Struct
from google.protobuf.wrappers_pb2 import BytesValue
from PIL import Image
from typing_extensions import override

from tachyron.processing import TransformConfig, build_manifest, run_sequential
from tachyron.remote import wire
from tachyron.remote.coordinator import Batch, listener
from tachyron.remote.worker import Worker, _retry

pytestmark = pytest.mark.skipif(
    sys.platform != "linux", reason="D2 supported Linux runtime"
)


@dataclass(frozen=True)
class Certificate:
    """Test identity with an explicit private issuer."""

    certificate: x509.Certificate
    private: ec.EllipticCurvePrivateKey

    def pem(self) -> bytes:
        """Return the leaf certificate."""
        return self.certificate.public_bytes(serialization.Encoding.PEM)

    def key(self) -> bytes:
        """Return an ephemeral key generated for this test."""
        return self.private.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        )


def issue(name: str, issuer: Certificate | None = None) -> Certificate:
    """Create an isolated test issuer or certificate valid for localhost."""
    private = ec.generate_private_key(ec.SECP256R1())
    subject = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, name)])
    now = datetime.now(UTC)
    cert = (
        x509.CertificateBuilder()
        .subject_name(subject)
        .issuer_name(issuer.certificate.subject if issuer else subject)
        .public_key(private.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - timedelta(minutes=1))
        .not_valid_after(now + timedelta(minutes=30))
        .add_extension(
            x509.BasicConstraints(ca=issuer is None, path_length=None), critical=True
        )
        .add_extension(
            x509.SubjectAlternativeName([x509.DNSName("localhost")]), critical=False
        )
        .sign(issuer.private if issuer else private, hashes.SHA256())
    )
    return Certificate(cert, private)


@dataclass(frozen=True)
class Lab:
    """Independent sessions in one disposable batch."""

    batch: Batch
    address: str
    ca: Certificate
    workers: tuple[Certificate, Certificate]

    def channel(self, identity: Certificate) -> grpc.Channel:
        """Connect to the real TLS listener with a caller-owned certificate."""
        credentials = grpc.ssl_channel_credentials(
            self.ca.pem(), identity.key(), identity.pem()
        )
        return grpc.secure_channel(self.address, credentials, options=wire.OPTIONS)


@pytest.fixture
def lab(tmp_path: Path, request: pytest.FixtureRequest) -> Generator[Lab]:
    """Start a TLS listener for a small deterministic mixed-format batch."""
    source = tmp_path / "source"
    source.mkdir()
    for index in range(12):
        with Image.new("RGB", (32 + index, 48), (index * 17, 140, 80)) as image:
            extension = "jpg" if index % 2 else "png"
            image.save(source / f"image-{index:02}.{extension}")
    scratch = tmp_path / "server"
    scratch.mkdir()
    ca = issue("ca")
    server = issue("localhost", ca)
    workers = (issue("one", ca), issue("two", ca))
    pipeline = getattr(request, "param", wire.PIPELINE)
    config = (
        wire.transform(pipeline)
        if pipeline == wire.RGB_PIPELINE
        else TransformConfig(16, 24)
    )
    batch = Batch(
        build_manifest(source),
        config,
        scratch,
        tmp_path / "results",
        {
            name: wire.fingerprint(cert.pem())
            for name, cert in zip(("one", "two"), workers, strict=True)
        },
    )
    credentials = grpc.ssl_server_credentials(
        [(server.key(), server.pem())], ca.pem(), require_client_auth=True
    )
    with listener(batch, "127.0.0.1:0", credentials) as port:
        yield Lab(batch, f"localhost:{port}", ca, workers)


def call(
    channel: grpc.Channel, name: str
) -> grpc.UnaryUnaryMultiCallable[Struct, Struct]:
    """Build a typed raw control RPC for negative assertions."""
    return channel.unary_unary(
        "/" + wire.SERVICE + "/" + name,
        request_serializer=Struct.SerializeToString,
        response_deserializer=Struct.FromString,
    )


def registration(name: str = "one", version: int = wire.VERSION) -> Struct:
    """Make a versioned hello with a fresh worker incarnation."""
    return wire.record(
        worker=name,
        incarnation=uuid.uuid4().hex,
        version=version,
        runtime=wire.runtime(),
        capacity=1,
    )


def new_claim(channel: grpc.Channel, name: str = "one") -> tuple[str, str]:
    """Register and claim the first pending entry."""
    session = wire.uuid_field(
        call(channel, "Register")(registration(name), timeout=3), "session"
    )
    request = wire.record(session=session, request=uuid.uuid4().hex)
    pull = call(channel, "Pull")
    first = pull(request, timeout=3)
    assert first == pull(request, timeout=3)
    return session, wire.uuid_field(first, "claim")


def upload(channel: grpc.Channel) -> grpc.StreamUnaryMultiCallable[BytesValue, Struct]:
    """Access the normal streaming publication endpoint."""
    return channel.stream_unary(
        "/" + wire.SERVICE + "/Upload",
        request_serializer=BytesValue.SerializeToString,
        response_deserializer=Struct.FromString,
    )


def metadata(session: str, claim: str, data: bytes) -> tuple[tuple[str, str], ...]:
    """Build canonical attempt metadata."""
    return (
        ("session", session),
        ("claim", claim),
        ("size", str(len(data))),
        ("sha256", sha256(data).hexdigest()),
    )


class _CancellableUpload(Protocol):
    """The stream-unary future stub omits its timeout annotation."""

    def future(
        self,
        request_iterator: Iterator[BytesValue],
        *,
        timeout: float,
        metadata: tuple[tuple[str, str], ...],
    ) -> grpc.Future[Struct]:
        """Start the streaming request without waiting for completion."""
        ...


def rejected(status: grpc.StatusCode, invoke: Callable[[], object]) -> None:
    """Assert that the listener preserves its failure classification."""
    with pytest.raises(grpc.RpcError) as error:
        invoke()
    assert error.value.code() == status


def test_identity_and_protocol_gate(lab: Lab) -> None:
    with lab.channel(issue("unknown", lab.ca)) as channel:
        rejected(
            grpc.StatusCode.PERMISSION_DENIED,
            lambda: call(channel, "Register")(registration(), timeout=3),
        )
    with lab.channel(issue("unknown", issue("other-ca"))) as channel:
        rejected(
            grpc.StatusCode.UNAVAILABLE,
            lambda: call(channel, "Register")(registration(), timeout=3),
        )
    with lab.channel(lab.workers[0]) as channel:
        register = call(channel, "Register")
        rejected(
            grpc.StatusCode.PERMISSION_DENIED,
            lambda: register(registration("two"), timeout=3),
        )
        rejected(
            grpc.StatusCode.FAILED_PRECONDITION,
            lambda: register(registration(version=0), timeout=3),
        )
        rejected(grpc.StatusCode.INVALID_ARGUMENT, lambda: register(registration()))


@pytest.mark.parametrize("lab", [wire.PIPELINE, wire.RGB_PIPELINE], indirect=True)
def test_registration_rejects_incompatible_pipeline_and_runtime(lab: Lab) -> None:
    pipeline = lab.batch.config.pipeline
    wrong = wire.PIPELINE if pipeline == wire.RGB_PIPELINE else wire.RGB_PIPELINE
    with lab.channel(lab.workers[0]) as channel:
        register = call(channel, "Register")
        for runtime in (wire.runtime(wrong), f"{pipeline}/pillow-0"):
            request = registration()
            request.fields["runtime"].string_value = runtime
            rejected(
                grpc.StatusCode.FAILED_PRECONDITION,
                lambda request=request: register(request, timeout=3),
            )
        assert not lab.batch.sessions
        hello = registration()
        hello.fields["runtime"].string_value = wire.runtime(pipeline)
        assert wire.uuid_field(register(hello, timeout=3), "session")


def test_stale_cross_session_and_cancelled_claims(lab: Lab) -> None:
    with lab.channel(lab.workers[0]) as one, lab.channel(lab.workers[1]) as two:
        session, key = new_claim(one)
        other, _ = new_claim(two, "two")
        data = b"invalid"
        rejected(
            grpc.StatusCode.PERMISSION_DENIED,
            lambda: upload(two)(
                iter([BytesValue(value=data)]),
                metadata=metadata(other, key, data),
                timeout=4,
            ),
        )
        rejected(
            grpc.StatusCode.FAILED_PRECONDITION,
            lambda: call(one, "Register")(registration(), timeout=3),
        )
        lab.batch.cancel()
        rejected(
            grpc.StatusCode.FAILED_PRECONDITION,
            lambda: upload(one)(
                iter([BytesValue(value=data)]),
                metadata=metadata(session, key, data),
                timeout=4,
            ),
        )
        assert not list(lab.batch.output.iterdir())


def test_expired_attempt_remains_indeterminate(lab: Lab) -> None:
    with lab.channel(lab.workers[0]) as channel:
        session, key = new_claim(channel)
        with lab.batch.lock:
            claim = lab.batch.claims[key]
            claim.expires = 0
        heartbeat = call(channel, "Heartbeat")
        status = heartbeat(
            wire.record(session=session, claim=key, available=0), timeout=3
        )
        assert wire.text(status, "state") == "indeterminate"
        fail = call(channel, "Fail")
        request = wire.record(session=session, claim=key, code="image_failed")
        rejected(grpc.StatusCode.FAILED_PRECONDITION, lambda: fail(request, timeout=3))
        offer = call(channel, "Pull")(
            wire.record(session=session, request=uuid.uuid4().hex), timeout=3
        )
        next_key = wire.uuid_field(offer, "claim")
        assert lab.batch.claims[next_key].entry != claim.entry
        request = wire.record(session=session, claim=next_key, code="image_failed")
        assert wire.text(fail(request, timeout=3), "state") == "image_failed"
        assert fail(request, timeout=3) == fail(request, timeout=3)


def test_bounded_and_interrupted_upload(lab: Lab) -> None:
    with lab.channel(lab.workers[0]) as one:
        session, key = new_claim(one)
        send = upload(one)
        part = BytesValue(value=b"abcd")
        declared = metadata(session, key, b"abcdefgh")
        rejected(
            grpc.StatusCode.DATA_LOSS,
            lambda: send(iter([part]), metadata=declared, timeout=4),
        )
        refused = metadata(session, key, data=b"a" * (wire.CHUNK_BYTES + 1))
        rejected(
            grpc.StatusCode.RESOURCE_EXHAUSTED,
            lambda: send(
                iter([BytesValue(value=b"a" * (wire.CHUNK_BYTES + 1))]),
                metadata=refused,
                timeout=4,
            ),
        )
        waiting, finish = Event(), Event()

        def interrupted() -> Iterator[BytesValue]:
            yield part
            waiting.set()
            finish.wait(4)

        future = cast("_CancellableUpload", send).future(
            interrupted(), metadata=declared, timeout=4
        )
        try:
            assert waiting.wait(3)
            deadline = time.monotonic() + 3
            while not list(lab.batch.output.iterdir()) and time.monotonic() < deadline:
                time.sleep(0.02)
            assert list(lab.batch.output.iterdir())
            assert future.cancel()
        finally:
            finish.set()
        deadline = time.monotonic() + 3
        while lab.batch.spool_bytes and time.monotonic() < deadline:
            time.sleep(0.02)
        assert lab.batch.spool_bytes == 0
        assert not list(lab.batch.output.iterdir())


def test_disk_full_and_retry_receipt(lab: Lab, monkeypatch: pytest.MonkeyPatch) -> None:
    with Image.new("L", (16, 24)) as image:
        data = BytesIO()
        image.save(data, format="PNG")
        payload = data.getvalue()
    with lab.channel(lab.workers[0]) as one:
        session, key = new_claim(one)
        fields = metadata(session, key, payload)
        send = upload(one)

        def publish() -> Struct:
            return send(iter([BytesValue(value=payload)]), metadata=fields, timeout=4)

        def full(*_args: object, **_kwargs: object) -> None:
            raise OSError(errno.ENOSPC, "simulated filesystem exhaustion")

        with monkeypatch.context() as failure:
            failure.setattr(wire, "fsync", full)
            rejected(grpc.StatusCode.RESOURCE_EXHAUSTED, publish)
        assert not list(lab.batch.output.iterdir())
        assert lab.batch.spool_bytes == 0
        assert lab.batch.results == {}
        assert publish() == publish()
        assert len(list(lab.batch.output.iterdir())) == 1
        assert lab.batch.spool_bytes == len(payload)


def test_real_disk_exhaustion(lab: Lab) -> None:
    configured = os.environ.get("TACHYRON_D2_TEST_TMPFS")
    if configured is None:
        pytest.skip("Requires a dedicated, bounded disposable tmpfs")
    parent = Path(configured)
    assert os.path.ismount(parent)
    assert shutil.disk_usage(parent).total <= 1024 * 1024
    output = parent / "output"
    output.mkdir()
    lab.batch.output = output
    filler = parent / "filler"
    filler.write_bytes(bytes(shutil.disk_usage(parent).free))
    assert shutil.disk_usage(parent).free == 0
    with lab.channel(lab.workers[0]) as channel:
        session, key = new_claim(channel)
        with Image.new("L", (16, 24)) as image:
            encoded = BytesIO()
            image.save(encoded, format="PNG")
        payload = encoded.getvalue()
        send = upload(channel)
        fields = metadata(session, key, payload)

        def submit() -> Struct:
            return send(iter([BytesValue(value=payload)]), metadata=fields, timeout=4)

        rejected(grpc.StatusCode.RESOURCE_EXHAUSTED, submit)
        assert not list(output.iterdir())
        assert lab.batch.spool_bytes == 0
        assert not lab.batch.results
        filler.unlink()
        assert wire.text(submit(), "state") == "succeeded"


@pytest.mark.spawn
@pytest.mark.parametrize("lab", [wire.PIPELINE, wire.RGB_PIPELINE], indirect=True)
def test_two_independent_workers_have_decoded_parity(lab: Lab, tmp_path: Path) -> None:
    stop = Event()
    start = Barrier(2)

    def agent(index: int, name: str) -> None:
        scratch = tmp_path / name
        scratch.mkdir()
        with lab.channel(lab.workers[index]) as channel:
            start.wait(timeout=8)
            Worker(channel, name, scratch, lab.batch.config.pipeline).run(stop)
        assert not list(scratch.iterdir())

    with ThreadPoolExecutor(max_workers=2) as threads:
        jobs = [threads.submit(agent, 0, "one"), threads.submit(agent, 1, "two")]
        try:
            for job in jobs:
                job.result(timeout=60)
        finally:
            stop.set()
    assert {
        worker
        for outcome, worker in lab.batch.results.values()
        if outcome == "succeeded"
    } == {"one", "two"}
    direct = tmp_path / "direct"
    sequential = run_sequential(
        build_manifest(tmp_path / "source"), direct, lab.batch.config
    )
    assert len(sequential.outcomes) == 12
    for result in sequential.outcomes:
        assert result.output_name is not None
        with (
            Image.open(direct / result.output_name) as expected,
            Image.open(lab.batch.output / result.output_name) as remote,
        ):
            assert remote.mode == lab.batch.config.output_mode
            assert (expected.mode, expected.size, expected.tobytes()) == (
                remote.mode,
                remote.size,
                remote.tobytes(),
            )


def test_retried_timeout_remains_indeterminate(monkeypatch: pytest.MonkeyPatch) -> None:
    class Deadline(grpc.RpcError):
        @override
        def code(self) -> grpc.StatusCode:
            return grpc.StatusCode.DEADLINE_EXCEEDED

    attempts = 0

    def timeout() -> None:
        nonlocal attempts
        attempts += 1
        raise Deadline

    def no_sleep(_delay: float) -> None:
        """Remove synthetic wait from this retry-count test."""

    monkeypatch.setattr(time, "sleep", no_sleep)
    with pytest.raises(wire.IndeterminateError):
        _retry(timeout, lambda: False)
    assert attempts == 3
