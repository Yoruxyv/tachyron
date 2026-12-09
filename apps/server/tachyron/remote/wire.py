# Copyright (c) 2026 Hans Valerie
"""Version, field validation, and limits for the Protobuf worker service."""

import re
from collections.abc import Callable, Generator, Iterator
from contextlib import contextmanager
from hashlib import sha256
from os import fsync, getenv
from pathlib import Path
from ssl import PEM_cert_to_DER_cert
from tempfile import NamedTemporaryFile

import grpc
from google.protobuf.struct_pb2 import Struct
from google.protobuf.wrappers_pb2 import BytesValue
from PIL import __version__ as pillow_version

from tachyron.processing.models import (
    DEFAULT_LIMITS,
    RgbTransformConfig,
    TransformConfig,
    transform_config,
)

SERVICE = "tachyron.worker.v1.WorkerTransport"
VERSION = 1
PIPELINE = "resize-grayscale-v1"
RGB_PIPELINE = "resize-rgb-v1"
PIPELINES = (PIPELINE, RGB_PIPELINE)
CHUNK_BYTES = 256 * 1024
MAX_BYTES = DEFAULT_LIMITS.max_file_bytes
CONTROL_TIMEOUT = 3.0
TRANSFER_TIMEOUT = 25.0
ATTEMPT_SECONDS = 90.0
HEARTBEAT_SECONDS = 2.0
MAX_WORKERS = 8
OPTIONS: tuple[tuple[str, int], ...] = (
    ("grpc.max_receive_message_length", CHUNK_BYTES + 1024),
    ("grpc.max_send_message_length", CHUNK_BYTES + 1024),
    ("grpc.enable_retries", 0),
)
RETRYABLE = frozenset(
    (
        grpc.StatusCode.UNAVAILABLE,
        grpc.StatusCode.DEADLINE_EXCEEDED,
        grpc.StatusCode.ABORTED,
    )
)
TOKEN = re.compile(r"[a-f0-9]{32}")
DIGEST = re.compile(r"[a-f0-9]{64}")


class RejectedError(ValueError):
    """A safe transport-level rejection."""

    def __init__(self, status: grpc.StatusCode, detail: str) -> None:
        """Retain the public rejection code and safe explanation."""
        super().__init__(detail)
        self.status = status


class IndeterminateError(RuntimeError):
    """The coordinator did not confirm the result before the retry budget ended."""


def fingerprint(pem: bytes) -> str:
    """Hash the leaf DER certificate, independently of its PEM formatting."""
    return sha256(PEM_cert_to_DER_cert(pem.decode("ascii"))).hexdigest()


def configured_pipeline() -> str:
    """Read the explicit process selection used by raw distributed commands."""
    pipeline = getenv("TACHYRON_REMOTE_PIPELINE", PIPELINE)
    if pipeline not in PIPELINES:
        raise ValueError("Unsupported remote pipeline")
    return pipeline


def transform(pipeline: str, width: int = 256, height: int = 256) -> TransformConfig:
    """Validate the deliberately fixed RGB extension and the legacy transform."""
    if pipeline not in PIPELINES:
        raise ValueError("Unsupported remote pipeline")
    if pipeline == RGB_PIPELINE and (width, height) != (256, 256):
        raise ValueError("Distributed RGB requires 256 Ã— 256 output")
    return transform_config(pipeline, width, height)


def output_limit(config: TransformConfig) -> int:
    """Bound RGB output before reserving disk while preserving the legacy limit."""
    if isinstance(config, RgbTransformConfig):
        return min(MAX_BYTES, config.max_output_bytes())
    return MAX_BYTES


def runtime(pipeline: str = PIPELINE) -> str:
    """Identify the supported wire, transform, and decoding runtime."""
    return f"{pipeline}/pillow-{pillow_version}"


def record(**fields: str | int | bool) -> Struct:
    """Encode a bounded control message using Protobuf well-known fields."""
    value = Struct()
    for name, item in fields.items():
        field = value.fields[name]
        if isinstance(item, bool):
            field.bool_value = item
        elif isinstance(item, int):
            field.number_value = item
        else:
            field.string_value = item
    return value


def text(value: Struct, name: str, *, limit: int = 128) -> str:
    """Require a bounded nonempty string field."""
    field = value.fields.get(name)
    if field is None or field.WhichOneof("kind") != "string_value":
        raise RejectedError(grpc.StatusCode.INVALID_ARGUMENT, f"Invalid field {name}")
    result = field.string_value
    if not result or len(result) > limit:
        raise RejectedError(grpc.StatusCode.INVALID_ARGUMENT, f"Invalid field {name}")
    return result


def number(value: Struct, name: str, low: int, high: int) -> int:
    """Require an exact bounded integer despite Struct's numeric encoding."""
    field = value.fields.get(name)
    if field is None or field.WhichOneof("kind") != "number_value":
        raise RejectedError(grpc.StatusCode.INVALID_ARGUMENT, f"Invalid field {name}")
    result = field.number_value
    if not low <= result <= high or not result.is_integer():
        raise RejectedError(grpc.StatusCode.INVALID_ARGUMENT, f"Invalid field {name}")
    return int(result)


def uuid_field(value: Struct, name: str) -> str:
    """Read a 128-bit identifier represented as lowercase hexadecimal."""
    result = text(value, name, limit=32)
    if not TOKEN.fullmatch(result):
        raise RejectedError(grpc.StatusCode.INVALID_ARGUMENT, f"Invalid field {name}")
    return result


def read_digest(value: Struct, name: str = "sha256") -> str:
    """Read a SHA-256 digest in canonical hexadecimal form."""
    result = text(value, name, limit=64)
    if not DIGEST.fullmatch(result):
        raise RejectedError(grpc.StatusCode.INVALID_ARGUMENT, "Invalid SHA-256")
    return result


def chunks(path: Path, active: Callable[[], bool]) -> Generator[BytesValue]:
    """Read one bounded frame at a time while the caller owns the stream."""
    with path.open("rb") as stream:
        while active() and (data := stream.read(CHUNK_BYTES)):
            yield BytesValue(value=data)


@contextmanager
def stage(
    frames: Iterator[BytesValue],
    directory: Path,
    size: int,
    digest: str,
    active: Callable[[], bool],
) -> Generator[Path]:
    """Verify length and digest, fsync bytes, and remove partials on every exit.

    The caller owns directory admission and keeps it alive through this context.
    """
    if not 1 <= size <= MAX_BYTES:
        raise RejectedError(grpc.StatusCode.RESOURCE_EXHAUSTED, "Byte limit exceeded")
    seen = 0
    hasher = sha256()
    with NamedTemporaryFile(dir=directory, prefix=".remote-") as stream:
        for frame in frames:
            if not active():
                raise RejectedError(grpc.StatusCode.CANCELLED, "Transfer cancelled")
            data = frame.value
            seen += len(data)
            if not 1 <= len(data) <= CHUNK_BYTES or seen > size:
                raise RejectedError(
                    grpc.StatusCode.RESOURCE_EXHAUSTED, "Frame or byte limit exceeded"
                )
            stream.write(data)
            hasher.update(data)
        if not active():
            raise RejectedError(grpc.StatusCode.CANCELLED, "Transfer cancelled")
        if seen != size or hasher.hexdigest() != digest:
            raise RejectedError(
                grpc.StatusCode.DATA_LOSS, "Transfer length or digest differs"
            )
        stream.flush()
        fsync(stream.fileno())
        yield Path(stream.name)
