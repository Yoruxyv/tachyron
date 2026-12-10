# Copyright (c) 2026 Hans Valerie
"""Bounded private archive transport for coordinated distributed recovery."""

import json
import os
import tarfile
from collections.abc import Generator
from contextlib import ExitStack, contextmanager
from dataclasses import asdict, dataclass
from hashlib import sha256
from pathlib import Path, PurePosixPath
from tempfile import TemporaryFile
from typing import BinaryIO, cast

from scripts import backup_archive as private
from scripts import deployment_ownership as ownership
from scripts.compose_backup import docker_operation
from scripts.compose_preflight import Docker, PreflightError

MANIFEST = "distributed.json"
CHECKPOINT = "checkpoint.json"
MAX_ARCHIVE = 2 * 2**30
MAX_CHECKPOINT = 2 * 2**20
MAX_ENTRIES = 8192
MAX_MANIFEST = 16384
PYTHON = "/app/.venv/bin/python"

_TAR_CAPTURE = """
import signal
import subprocess
import sys
signal.alarm(290)
limit = int(sys.argv[1])
with subprocess.Popen(
    ["/bin/tar", "--sort=name", "--format=gnu", "-C", "/archive", "-cf", "-", "."],
    stdout=subprocess.PIPE,
) as child:
    assert child.stdout is not None
    try:
        while block := child.stdout.read(2**20):
            limit -= len(block)
            if limit < 0:
                raise SystemExit(1)
            sys.stdout.buffer.write(block)
        if child.wait(timeout=5):
            raise SystemExit(1)
    finally:
        if child.poll() is None:
            child.kill()
"""

_TAR_RESTORE = """
import pathlib
import subprocess
import sys
if any(pathlib.Path("/archive").iterdir()):
    raise SystemExit(1)
subprocess.run(
    ["/bin/tar", "--numeric-owner", "-C", "/archive", "-xpf", "-"],
    stdin=sys.stdin.buffer,
    timeout=285,
    check=True,
)
"""


@dataclass(frozen=True)
class Part:
    """One exact and bounded checked stream."""

    bytes: int
    digest: str

    def __post_init__(self) -> None:
        if (
            type(self.bytes) is not int
            or not 0 < self.bytes <= MAX_ARCHIVE
            or not private.HEX64.fullmatch(self.digest)
        ):
            raise ValueError


def roles(mode: str) -> tuple[str, ...]:
    return ("state", "jetstream", "outbox") if mode == "stream" else ("state",)


def encode(value: object) -> bytes:
    return json.dumps(value, sort_keys=True, separators=(",", ":")).encode()


def hash_stream(stream: BinaryIO, limit: int) -> Part:
    stream.seek(0)
    check = sha256()
    size = 0
    while block := stream.read(2**20):
        size += len(block)
        if size > limit:
            raise ValueError("Distributed payload exceeds its bound")
        check.update(block)
    stream.seek(0)
    return Part(size, check.hexdigest())


def _safe_name(name: str) -> PurePosixPath:
    value = PurePosixPath(name)
    if value.is_absolute() or ".." in value.parts or "\\" in name or len(name) > 512:
        raise ValueError("Unsafe distributed archive path")
    return value


def verify_tar(stream: BinaryIO, role: str) -> Part:
    """Reject aliases, special files and traversal before extraction."""
    info = hash_stream(stream, MAX_ARCHIVE)
    seen: dict[PurePosixPath, str] = {}
    with tarfile.open(fileobj=stream, mode="r:") as archive:
        for item in archive:
            name = _safe_name(item.name)
            _check_role(name, role)
            if len(seen) >= MAX_ENTRIES or name in seen or item.mode & 0o7000:
                raise ValueError("Unexpected distributed archive entry")
            if name != PurePosixPath() and seen.get(name.parent) != "directory":
                raise ValueError("Distributed archive parent is missing or unsafe")
            if item.isdir():
                kind = "directory"
            elif item.isfile() or (
                item.islnk() and seen.get(_safe_name(item.linkname)) == "file"
            ):
                kind = "file"
            else:
                raise ValueError("Unsupported distributed archive entry")
            seen[name] = kind
    if seen.get(PurePosixPath()) != "directory":
        raise ValueError("Distributed archive has no volume root")
    stream.seek(0)
    return info


def _check_role(path: PurePosixPath, role: str) -> None:
    if not path.parts:
        return
    top, *tail = path.parts
    if role == "jetstream" and top == "jetstream":
        return
    if role == "outbox" and not tail:
        stem, extension = path.stem, path.suffix
        if top in {".owner", ".pipeline"} or (
            extension in {".event", ".receipt"}
            and len(stem) == 32
            and all(ch in "0123456789abcdef" for ch in stem)
        ):
            return
    if role == "state" and top in {
        ".owner",
        ".pipeline",
        "inputs",
        "results",
        "candidates",
        "seal.json",
        "admitted",
        "cancelled",
        "source",
        "events",
    }:
        return
    raise ValueError("Unexpected file at the recovery volume boundary")


@dataclass(frozen=True)
class Archive:
    """Verified manifest and descriptors retained through restore."""

    metadata: dict[str, object]
    digest: str
    slots: dict[str, BinaryIO]
    parts: dict[str, Part]
    checkpoint: dict[str, object]


@contextmanager
def checked(path: Path, trusted: str | None = None) -> Generator[Archive, None, None]:
    private.verify_private_root(path)
    with private.open_private(path / MANIFEST) as (manifest, stat):
        data = manifest.read(MAX_MANIFEST + 1)
        if not 0 < len(data) <= MAX_MANIFEST or len(data) != stat.st_size:
            raise ValueError("Invalid distributed manifest size")
    digest = sha256(data).hexdigest()
    if trusted is not None and digest != trusted:
        raise PreflightError(
            "recovery-manifest",
            "The archive differs from the recorded recovery manifest.",
        )
    metadata = cast(
        "dict[str, object]", json.loads(data, object_pairs_hook=private.unique_members)
    )
    if metadata.get("version") != 1 or metadata.get("mode") not in {"batch", "stream"}:
        raise ValueError("Unsupported distributed archive")
    expected = (*roles(cast("str", metadata["mode"])), "checkpoint")
    if {child.name for child in path.iterdir()} != {
        MANIFEST,
        CHECKPOINT,
        *(f"{role}.tar" for role in expected[:-1]),
    }:
        raise ValueError("Unexpected distributed archive file set")
    parts = {
        name: Part(cast("int", part["bytes"]), cast("str", part["digest"]))
        for name, part in cast(
            "dict[str, dict[str, object]]", metadata["parts"]
        ).items()
    }
    if set(parts) != set(expected):
        raise ValueError("Missing distributed archive part")
    with ExitStack() as stack:
        slots: dict[str, BinaryIO] = {}
        for role in expected[:-1]:
            stream, _ = stack.enter_context(private.open_private(path / f"{role}.tar"))
            if verify_tar(stream, role) != parts[role]:
                raise ValueError(
                    "Distributed archive payload differs from its manifest"
                )
            slots[role] = stream
        checkpoint_stream, _ = stack.enter_context(
            private.open_private(path / CHECKPOINT)
        )
        if hash_stream(checkpoint_stream, MAX_CHECKPOINT) != parts["checkpoint"]:
            raise ValueError("Distributed checkpoint differs from its manifest")
        checkpoint = cast(
            "dict[str, object]",
            json.load(checkpoint_stream, object_pairs_hook=private.unique_members),
        )
        yield Archive(metadata, digest, slots, parts, checkpoint)


def create_private(path: Path) -> BinaryIO:
    """Create an owner-only output without following an existing alias."""
    return os.fdopen(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "wb")


def publish_archive(path: Path, metadata: dict[str, object]) -> str:
    data = encode(metadata)
    if len(data) > MAX_MANIFEST:
        raise ValueError("Distributed manifest is too large")
    ownership.write_record(path / MANIFEST, metadata, exclusive=True)
    recorded = (path / MANIFEST).read_bytes()
    return sha256(recorded).hexdigest()


def transfer(
    docker: Docker, image: str, volume: str, stream: BinaryIO, *, writing: bool
) -> None:
    """Give a bounded tar helper access to only one identified local volume."""
    suffix = "" if writing else ",readonly"
    caps = ["--cap-add", "DAC_OVERRIDE"]
    if writing:
        caps.extend(("--cap-add", "FOWNER", "--cap-add", "CHOWN"))
    arguments = [
        "run",
        "--rm",
        "--pull",
        "never",
        "--log-driver",
        "none",
        "--network",
        "none",
        "--read-only",
        "--security-opt",
        "no-new-privileges",
        "--user",
        "0:0",
        "--cap-drop",
        "ALL",
        *caps,
        "--mount",
        f"type=volume,src={volume},dst=/archive,volume-nocopy{suffix}",
    ]
    if writing:
        arguments.append("-i")
    arguments.extend(
        (
            "--entrypoint",
            PYTHON,
            image,
            "-c",
            _TAR_RESTORE if writing else _TAR_CAPTURE,
            str(MAX_ARCHIVE),
        )
    )
    if writing:
        stream.seek(0)
        docker_operation(docker, arguments, timeout=300, source=stream)
    else:
        docker_operation(docker, arguments, timeout=300, destination=stream)


def capture_part(docker: Docker, image: str, volume: str, path: Path) -> Part:
    with create_private(path) as stream:
        transfer(docker, image, volume, stream, writing=False)
        os.fsync(stream.fileno())
    with private.open_private(path) as (stream, _):
        return verify_tar(stream, volume.rsplit("_", 1)[-1])


def prove_part(docker: Docker, image: str, volume: str, expected: Part) -> None:
    with TemporaryFile() as stream:
        bounded = cast(
            "BinaryIO", stream
        )  # The Windows tempfile wrapper exposes the same binary interface.
        transfer(docker, image, volume, bounded, writing=False)
        if verify_tar(bounded, volume.rsplit("_", 1)[-1]) != expected:
            raise PreflightError(
                "recovery-volume",
                "Restored bytes or metadata differ from the sealed source volume.",
            )


def parts_json(parts: dict[str, Part]) -> dict[str, object]:
    return {name: asdict(part) for name, part in parts.items()}
