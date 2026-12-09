# Copyright (c) 2026 Hans Valerie
"""Bounded wire envelope, immutable event identity, and producer staging."""

import json
import re
from dataclasses import dataclass
from hashlib import sha256
from pathlib import Path
from typing import Literal, cast
from uuid import UUID, uuid5

from tachyron.processing.dataset import read_input
from tachyron.processing.models import ResourceLimits
from tachyron.remote import wire
from tachyron.remote.storage import durable_write

SUBJECT = "tachyron.ingress"
STREAM = "TACHYRON_INGRESS_V1"
CONSUMER = "tachyron-stream-v1"
MAX_INPUT = 1024 * 1024
_HEADER = 512
MAX_MESSAGE = MAX_INPUT + _HEADER + 1
MAX_OUTBOX = 128
TOKEN = re.compile(r"[a-z0-9][a-z0-9_-]{0,31}")
_LIMITS = ResourceLimits(max_file_bytes=MAX_MESSAGE)
_PIPELINE_LIMITS = ResourceLimits(max_file_bytes=32)
_PIPELINE_MARKER = ".pipeline"
_NAMESPACE = UUID("8fd71743-4ed2-4d37-99c1-82d93af5b835")
Status = Literal["accepted", "rejected", "indeterminate"]


class StagedIdentityConflictError(ValueError):
    """A staged logical event was offered with a different immutable input."""


@dataclass(frozen=True, slots=True)
class Event:
    """An image version bound to a broker-authorized producer subject."""

    producer: str
    event_id: str
    generation: int
    image: bytes
    pipeline: str = wire.PIPELINE

    def __post_init__(self) -> None:
        if (
            not TOKEN.fullmatch(self.producer)
            or UUID(hex=self.event_id).hex != self.event_id
            or type(self.generation) is not int
            or not 0 <= self.generation <= 2**31 - 1
            or self.pipeline not in wire.PIPELINES
            or not 1 <= len(self.image) <= MAX_INPUT
        ):
            raise ValueError("Invalid event identity, generation or image size")

    @property
    def subject(self) -> str:
        return f"{SUBJECT}.{self.producer}"

    @property
    def key(self) -> str:
        """A stable batch identity independent of delivery sequence."""
        return uuid5(
            _NAMESPACE,
            f"{self.producer}/{self.event_id}/{self.generation}/{self.pipeline}",
        ).hex

    @property
    def digest(self) -> str:
        return sha256(self.image).hexdigest()

    @property
    def transport_id(self) -> str:
        return f"{self.key}-{self.digest}"

    def encode(self) -> bytes:
        """Encode a versioned JSON header followed by exact immutable image bytes."""
        header = json.dumps(
            {
                "version": 1,
                "event_id": self.event_id,
                "generation": self.generation,
                "pipeline": self.pipeline,
                "digest": self.digest,
            },
            separators=(",", ":"),
        ).encode()
        return header + b"\n" + self.image

    @classmethod
    def decode(cls, subject: str, data: bytes) -> "Event":
        """Derive producer identity from the authorized subject, never the body."""
        prefix, _, producer = subject.rpartition(".")
        if prefix != SUBJECT or len(data) > MAX_MESSAGE:
            raise ValueError("Invalid ingress subject or envelope size")
        header, separator, image = data.partition(b"\n")
        if not separator or len(header) > _HEADER:
            raise ValueError("Invalid stream header size")
        fields: object = json.loads(header)
        if not isinstance(fields, dict):
            raise TypeError("Invalid stream header")
        values = cast("dict[str, object]", fields)
        if (
            set(values) != {"version", "event_id", "generation", "pipeline", "digest"}
            or type(values["version"]) is not int
            or values["version"] != 1
            or not isinstance(values["pipeline"], str)
            or not isinstance(values["event_id"], str)
            or not isinstance(values["generation"], int)
        ):
            raise ValueError("Unsupported stream envelope")
        event = cls(
            producer,
            values["event_id"],
            values["generation"],
            image,
            values["pipeline"],
        )
        if event.digest != values["digest"]:
            raise ValueError("Image digest differs from the envelope")
        return event


@dataclass(frozen=True, slots=True)
class Receipt:
    """Producer knowledge about broker acceptance, independent of completion."""

    status: Status
    detail: str
    sequence: int | None = None


def _recover_staged(path: Path, expected: Event, image: Path | None) -> Event:
    stored = Event.decode(expected.subject, read_input(path.parent, path.name, _LIMITS))
    if stored.key != expected.key:
        raise ValueError("Staged event differs from its requested identity")
    if image is not None and stored.image != read_input(
        image.parent, image.name, _LIMITS
    ):
        raise StagedIdentityConflictError(
            "Event identity already stages different bytes"
        )
    return stored


def bind_pipeline(root: Path, pipeline: str, *, legacy: bool) -> None:
    """Pin RGB under the caller's directory lock without modifying old grayscale state."""
    wire.transform(pipeline)
    marker = root / _PIPELINE_MARKER
    expected = f"{pipeline}\n".encode("ascii")
    try:
        saved = read_input(root, marker.name, _PIPELINE_LIMITS)
    except FileNotFoundError:
        if pipeline == wire.PIPELINE:
            return
        if legacy:
            raise StagedIdentityConflictError(
                "Use a new stream namespace for RGB"
            ) from None
        durable_write(marker, expected)
        return
    if saved != expected:
        raise StagedIdentityConflictError("Stream namespace uses a different pipeline")


def stage(
    root: Path,
    producer: str,
    event_id: UUID,
    generation: int,
    image: Path | None,
    pipeline: str = wire.PIPELINE,
) -> Event:
    """Seal a request before publishing or recover its exact staged payload."""
    provisional = Event(producer, event_id.hex, generation, b"identity", pipeline)
    bind_pipeline(
        root,
        pipeline,
        legacy=pipeline == wire.RGB_PIPELINE and any(root.glob("*.event")),
    )
    path = root / f"{provisional.key}.event"
    if path.exists():
        return _recover_staged(path, provisional, image)
    if image is None:
        raise ValueError("A new event requires an image")
    # The outbox directory contains only application-managed event and receipt files.
    if sum(1 for _ in root.glob("*.event")) >= MAX_OUTBOX:
        raise ValueError("Producer outbox is full")
    event = Event(
        producer,
        event_id.hex,
        generation,
        read_input(image.parent, image.name, _LIMITS),
        pipeline,
    )
    durable_write(path, event.encode())
    return event
