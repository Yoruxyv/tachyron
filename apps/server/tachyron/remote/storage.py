# Copyright (c) 2026 Hans Valerie
"""Exclusive durable volume, sealed inputs, and immutable output candidates."""

from __future__ import annotations

import json
import os
import re
from collections.abc import Generator, Mapping
from contextlib import contextmanager
from dataclasses import asdict
from hashlib import sha256
from importlib import import_module
from pathlib import Path
from typing import BinaryIO, Protocol, TypedDict, cast
from uuid import uuid4

from tachyron.processing import DatasetManifest, ManifestEntry, TransformConfig
from tachyron.processing.dataset import dataset_root, read_input, validate_manifest
from tachyron.processing.models import DEFAULT_LIMITS, ProcessingError
from tachyron.processing.processor import output_filename
from tachyron.remote import wire

_SEAL_BYTES = 16 * 1024 * 1024
_FENCED_STAGING = b"fenced-coordinator-staging:"
_CANDIDATE = re.compile(r"[0-9]{1,3}-[1-3]-[0-9a-f]{32}\.png")
_PARTIAL = re.compile(r"\.remote-[a-z0-9_]{8}")


class _Flock(Protocol):
    LOCK_EX: int
    LOCK_NB: int

    def flock(self, lock: BinaryIO, flags: int) -> None: ...


class _Dimensions(TypedDict):
    width: int
    height: int


class _Entry(TypedDict):
    relative_path: str
    size_bytes: int
    sha256: str


class IntegrityError(ValueError):
    """A committed or sealed blob cannot be read with its expected identity."""


class BatchConflictError(ValueError):
    """A proposed workload differs from the durable workload for this identity."""


def _sync_directory(directory: Path) -> None:
    descriptor = os.open(directory, os.O_RDONLY)
    try:
        os.fsync(descriptor)
    finally:
        os.close(descriptor)


def durable_write(path: Path, data: bytes, *, private: bool = False) -> None:
    """Install an atomic, synced file using a bounded per-name temporary path."""
    temporary = path.with_name(f".{path.name}.tmp")
    try:
        if private:
            # A prior process can leave this entry behind while holding the volume lock.
            temporary.unlink(missing_ok=True)
            descriptor = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            stream = os.fdopen(descriptor, "wb")
        else:
            stream = temporary.open("wb")
        with stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        temporary.replace(path)
        _sync_directory(path.parent)
    finally:
        temporary.unlink(missing_ok=True)


@contextmanager
def own_directory(path: Path) -> Generator[Path]:
    """Hold the private directory's Linux ownership lock for the operation."""
    fcntl = cast("_Flock", import_module("fcntl"))
    root = dataset_root(path)
    with (root / ".owner").open("a+b") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as error:
            raise ValueError("Durable batch volume is already owned") from error
        yield root


@contextmanager
def own_volume(path: Path) -> Generator[Volume]:
    """Hold ownership until all listener threads and the ledger client stop."""
    with own_directory(path) as root:
        yield Volume(root)


class Volume:
    """Operator-private storage on a single persistent local filesystem."""

    replica_identity: str | None = None

    def __init__(self, root: Path, *, fence_identity: str | None = None):
        self.root = root
        self.fence_identity = fence_identity
        self.inputs = root / "inputs"
        self.candidates = root / "candidates"
        self.results = root / "results"
        for directory in (self.inputs, self.candidates, self.results):
            directory.mkdir(mode=0o700, exist_ok=True)
            dataset_root(directory)
            if directory.stat().st_dev != root.stat().st_dev:
                raise ValueError("Durable batch directories must share one filesystem")
        _sync_directory(root)

    @property
    def sealed(self) -> bool:
        """Whether the initial dataset snapshot is durable."""
        path = self.root / "seal.json"
        if self.fence_identity is not None and path.is_file():
            return not read_input(self.root, path.name, DEFAULT_LIMITS).startswith(
                _FENCED_STAGING
            )
        return path.is_file()

    def _seal_version(self) -> int:
        if self.fence_identity is not None:
            return 3
        return 2 if self.replica_identity is not None else 1

    @property
    def admitted(self) -> bool:
        """Whether the initial roster was completely initialized before serving."""
        return (self.root / "admitted").is_file()

    def mark_admitted(self) -> None:
        """Record the boundary after which missing metadata is an integrity error."""
        durable_write(self.root / "admitted", b"1\n")

    @property
    def cancelled(self) -> bool:
        """Whether cancellation must run to completion on every restart."""
        return (self.root / "cancelled").is_file()

    def mark_cancelled(self) -> None:
        """Durably fence dispatch before updating any individual task."""
        durable_write(self.root / "cancelled", b"1\n")

    def seal(
        self,
        batch: str,
        manifest: DatasetManifest | None,
        config: TransformConfig | None,
    ) -> tuple[DatasetManifest, TransformConfig, str]:
        """Stage inputs on first admission or validate the retained snapshot."""
        pipeline = wire.PIPELINE if config is None else config.pipeline
        raw = self._seal_bytes(batch, manifest, config)
        data = cast("Mapping[str, object]", json.loads(raw))
        if (
            data["version"] != self._seal_version()
            or data.get("result_replica") != self.replica_identity
            or data.get("coordinator_volume") != self.fence_identity
            or data["batch"] != batch
            or data["runtime"] != wire.runtime(pipeline)
        ):
            raise ValueError("Durable batch seal has incompatible identity or runtime")
        saved = wire.transform(pipeline, **cast("_Dimensions", data["config"]))
        if config is not None and config != saved:
            raise BatchConflictError("Transform differs from durable batch seal")
        entries = tuple(
            ManifestEntry(**item) for item in cast("list[_Entry]", data["entries"])
        )
        if any(not wire.DIGEST.fullmatch(entry.sha256) for entry in entries):
            raise ValueError("Durable input digest is invalid")
        retained = DatasetManifest(
            self.inputs, entries, str(data["manifest"]), DEFAULT_LIMITS
        )
        validate_manifest(retained)
        if manifest is not None and manifest.sha256 != retained.sha256:
            raise BatchConflictError("Input dataset differs from durable batch seal")
        for digest, size in {(item.sha256, item.size_bytes) for item in entries}:
            self.verify(self.inputs / digest, size, digest)
        return retained, saved, sha256(raw).hexdigest()

    def _seal_bytes(
        self,
        batch: str,
        manifest: DatasetManifest | None,
        config: TransformConfig | None,
    ) -> bytes:
        path = self.root / "seal.json"
        if self.sealed:
            raw = read_input(self.root, path.name, DEFAULT_LIMITS)
            if len(raw) > _SEAL_BYTES:
                raise ValueError("Durable batch seal exceeds its byte limit")
            return raw
        if manifest is None or config is None or self.admitted or self.cancelled:
            raise ValueError("A new durable batch requires an input dataset")
        self._bind_fenced_staging(batch, path)
        raw = self._stage_inputs(batch, manifest, config)
        durable_write(path, raw)
        return raw

    def _bind_fenced_staging(self, batch: str, path: Path) -> None:
        if self.fence_identity is None:
            return
        marker = _FENCED_STAGING + f"{batch}:{self.fence_identity}".encode()
        if not path.exists():
            durable_write(path, marker, private=True)
        elif read_input(self.root, path.name, DEFAULT_LIMITS) != marker:
            raise IntegrityError("Fenced input staging belongs to another batch")

    def _stage_inputs(
        self, batch: str, manifest: DatasetManifest, config: TransformConfig
    ) -> bytes:
        source = dataset_root(manifest.root)
        if source.is_relative_to(self.root) or self.root.is_relative_to(source):
            raise ValueError("Input dataset and durable volume must be separate")
        validate_manifest(manifest)
        wire.transform(config.pipeline, config.width, config.height)
        manifest.limits.check_output(config, len(manifest.entries))
        raw = json.dumps(
            {
                "version": self._seal_version(),
                **(
                    {"coordinator_volume": self.fence_identity}
                    if self.fence_identity is not None
                    else {}
                ),
                **(
                    {"result_replica": self.replica_identity}
                    if self.replica_identity is not None
                    else {}
                ),
                "batch": batch,
                "volume": uuid4().hex,
                "runtime": wire.runtime(config.pipeline),
                "manifest": manifest.sha256,
                "config": {"width": config.width, "height": config.height},
                "entries": [asdict(entry) for entry in manifest.entries],
            },
            sort_keys=True,
            separators=(",", ":"),
        ).encode("utf-8")
        if len(raw) > _SEAL_BYTES:
            raise ValueError("Durable batch seal exceeds its byte limit")
        self.cleanup(self.inputs, set(), admission=True)
        for entry in manifest.entries:
            blob = self.inputs / entry.sha256
            if blob.is_file():
                continue
            data = read_input(manifest.root, entry.relative_path, manifest.limits)
            if (
                len(data) != entry.size_bytes
                or sha256(data).hexdigest() != entry.sha256
            ):
                raise ValueError("Dataset changed during durable input staging")
            durable_write(blob, data)
        return raw

    @staticmethod
    def verify(path: Path, size: int, digest: str) -> None:
        """Require a complete, bounded blob with the ledger's expected identity."""
        try:
            data = read_input(path.parent, path.name, DEFAULT_LIMITS)
        except (OSError, ProcessingError) as error:
            raise IntegrityError(
                "A referenced durable blob is missing or unreadable"
            ) from error
        if len(data) != size or sha256(data).hexdigest() != digest:
            raise IntegrityError(
                "A referenced durable blob failed integrity verification"
            )

    def prepare_candidate(
        self, staged: Path, name: str, size: int, digest: str
    ) -> Path:
        """Persist a candidate directory entry before a terminal ledger write."""
        candidate = self.candidates / name
        try:
            os.link(staged, candidate)
        except FileExistsError:
            self.verify(candidate, size, digest)
        try:
            _sync_directory(self.candidates)
        except OSError:
            candidate.unlink(missing_ok=True)
            raise
        return candidate

    def expose(
        self, candidate: Path, entry: ManifestEntry, size: int, digest: str
    ) -> None:
        """Alias the committed candidate under its task's only public filename."""
        result = self.results / output_filename(entry.relative_path)
        try:
            os.link(candidate, result)
        except FileExistsError:
            self.verify(result, size, digest)
        _sync_directory(self.results)

    def verify_result(
        self, entry: ManifestEntry, size: int, digest: str, *, missing_ok: bool = False
    ) -> None:
        """Check a visible alias if present, allowing its absence only in recovery."""
        result = self.results / output_filename(entry.relative_path)
        try:
            result.lstat()
        except FileNotFoundError:
            if missing_ok:
                return
        self.verify(result, size, digest)

    def audit_results(self, expected: set[str]) -> None:
        """Reject files without a corresponding authoritative terminal reference."""
        with os.scandir(self.results) as files:
            for item in files:
                if item.name not in expected or not item.is_file(follow_symlinks=False):
                    raise IntegrityError(
                        "Output directory contains an unreferenced result"
                    )

    @staticmethod
    def cleanup(directory: Path, keep: set[str], *, admission: bool = False) -> None:
        """Remove only known owned files, after a bounded audit of the directory."""
        stale: list[Path] = []
        with os.scandir(directory) as files:
            for index, item in enumerate(files):
                if index >= 3010:
                    raise ValueError("Durable staging directory exceeds cleanup bounds")
                name = item.name
                owned = (
                    bool(
                        wire.DIGEST.fullmatch(name)
                        or (
                            name.startswith(".")
                            and name.endswith(".tmp")
                            and wire.DIGEST.fullmatch(name[1:-4])
                        )
                    )
                    if admission
                    else bool(_CANDIDATE.fullmatch(name) or _PARTIAL.fullmatch(name))
                )
                if not owned or not item.is_file(follow_symlinks=False):
                    raise ValueError("Unexpected file in durable staging directory")
                if name not in keep:
                    stale.append(Path(item.path))
        for path in stale:
            path.unlink()
        if stale:
            _sync_directory(directory)
