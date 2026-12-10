# Copyright (c) 2026 Hans Valerie
"""A private second store for fenced raw batch results."""

import logging
import os
import re
import stat
from collections.abc import Callable, Generator, Mapping
from contextlib import contextmanager, suppress
from dataclasses import dataclass
from hashlib import sha256
from pathlib import Path
from tempfile import mkstemp
from typing import cast

from typing_extensions import override

from tachyron.processing import DatasetManifest, ManifestEntry, TransformConfig
from tachyron.processing.dataset import read_input
from tachyron.processing.models import DEFAULT_LIMITS, ProcessingError
from tachyron.processing.processor import output_filename
from tachyron.remote import wire
from tachyron.remote.storage import (
    IntegrityError,
    Volume,
    _sync_directory,
    durable_write,
    own_directory,
)

_LOG = logging.getLogger(__name__)
_BINDING = "result-binding"
_ESCAPE = re.compile(r"\\(040|011|012|134)")


def _unescape(value: str) -> str:
    return _ESCAPE.sub(lambda match: chr(int(match[1], 8)), value)


@dataclass(frozen=True)
class Placement:
    """Identity of a private directory on a retained mount."""

    mount: str
    device: str
    origin: Path
    inode: int


def _private(path: Path, *, directory: bool) -> os.stat_result:
    info = path.lstat()
    expected = stat.S_ISDIR if directory else stat.S_ISREG
    effective_uid = cast("Callable[[], int] | None", getattr(os, "geteuid", None))
    if (
        not expected(info.st_mode)
        or effective_uid is None
        or info.st_uid != effective_uid()
        or info.st_mode & 0o077
    ):
        raise IntegrityError("Unsafe replica storage entry")
    return info


def _owned_subdirectory(path: Path, root: Path) -> None:
    if _placement(path).mount != _placement(root).mount:
        raise IntegrityError("Unexpected mount inside result storage")


def _placement(root: Path) -> Placement:
    if not root.is_absolute() or root != root.resolve(strict=True):
        raise IntegrityError("Replica storage requires direct paths")
    info = _private(root, directory=True)
    selected: Placement | None = None
    depth = 0
    for line in Path("/proc/self/mountinfo").read_text(encoding="utf-8").splitlines():
        mount, _, device, origin, target, *_ = line.split()
        target_path = Path(_unescape(target))
        if (
            target_path != Path("/")
            and root.is_relative_to(target_path)
            and len(target_path.parts) > depth
        ):
            depth = len(target_path.parts)
            selected = Placement(
                mount,
                device,
                Path(_unescape(origin)) / root.relative_to(target_path),
                info.st_ino,
            )
    if selected is None:
        raise IntegrityError("Replica storage requires retained mounts")
    return selected


def _distinct(primary: Placement, mirror: Placement) -> None:
    if primary.mount == mirror.mount or (
        primary.device == mirror.device
        and (
            primary.inode == mirror.inode
            or primary.origin.is_relative_to(mirror.origin)
            or mirror.origin.is_relative_to(primary.origin)
        )
    ):
        raise IntegrityError("Result stores overlap")


def _lock_entry(root: Path) -> None:
    try:
        info = _private(root / ".owner", directory=False)
    except FileNotFoundError:
        return
    if info.st_nlink != 1:
        raise IntegrityError("Unsafe replica ownership lock")


def _prepare_private_locks(*roots: Path) -> None:
    for root in roots:
        _lock_entry(root)
    for root in roots:
        try:
            descriptor = os.open(
                root / ".owner",
                os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0),
                0o600,
            )
        except FileExistsError:
            _lock_entry(root)
        else:
            os.close(descriptor)


@contextmanager
def own_replicated_volume(primary: Path, mirror: Path) -> Generator["ReplicatedVolume"]:
    """Hold both original store locks before verifying or mutating results."""
    left, right = _placement(primary), _placement(mirror)
    if primary.is_relative_to(mirror) or mirror.is_relative_to(primary):
        raise IntegrityError("Result stores overlap")
    _distinct(left, right)
    _prepare_private_locks(primary, mirror)
    identity = sha256(
        f"{right.device}\n{right.origin}\n{right.inode}".encode()
    ).hexdigest()
    with own_directory(primary) as root, own_directory(mirror) as replica:
        yield ReplicatedVolume(root, replica, identity)


def _verified(path: Path, size: int, digest: str) -> bytes:
    _private(path, directory=False)
    try:
        data = read_input(path.parent, path.name, DEFAULT_LIMITS)
    except (OSError, ProcessingError) as error:
        raise IntegrityError("Result copy cannot be verified") from error
    if (
        not 1 <= len(data) == size <= wire.MAX_BYTES
        or sha256(data).hexdigest() != digest
    ):
        raise IntegrityError("Result copy does not match Cassandra")
    return data


def _install(path: Path, data: bytes, size: int, digest: str, *, repair: bool) -> None:
    descriptor, name = mkstemp(prefix=".remote-", dir=path.parent)
    temporary = Path(name)
    try:
        with os.fdopen(descriptor, "wb") as stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        _verified(temporary, size, digest)
        if repair:
            temporary.replace(path)
        else:
            with suppress(FileExistsError):
                os.link(temporary, path)
        temporary.unlink(missing_ok=True)
        _sync_directory(path.parent)
        _verified(path, size, digest)
    finally:
        temporary.unlink(missing_ok=True)


def _candidate(path: Path, *, alias: Path | None = None) -> bool:
    """Audit shape and hardlinks without trusting the file's content."""
    try:
        info = _private(path, directory=False)
    except FileNotFoundError:
        return False
    linked = False
    if alias is not None:
        with suppress(FileNotFoundError):
            linked = os.path.samestat(info, _private(alias, directory=False))
    if info.st_nlink != 1 + int(linked) or info.st_size > wire.MAX_BYTES:
        raise IntegrityError("Unsafe or oversized result copy")
    return True


def _available(path: Path, size: int, digest: str) -> bytes | None:
    try:
        return _verified(path, size, digest)
    except (FileNotFoundError, IntegrityError):
        return None


class ReplicatedVolume(Volume):
    """One independently mounted copy beside the ordinary result store."""

    def __init__(self, root: Path, mirror: Path, identity: str):
        self.replica_identity = identity
        self.mirror = mirror
        self.mirrored_candidates = mirror / "candidates"
        super().__init__(root)
        for directory in (self.inputs, self.candidates, self.results):
            _owned_subdirectory(directory, self.root)

    @override
    def seal(
        self,
        batch: str,
        manifest: DatasetManifest | None,
        config: TransformConfig | None,
        *,
        read_only: bool = False,
    ) -> tuple[DatasetManifest, TransformConfig, str]:
        retained, transform, seal = super().seal(batch, manifest, config)
        binding = self.mirror / _BINDING
        expected = (seal + "\n").encode("ascii")
        try:
            metadata = _private(binding, directory=False)
        except FileNotFoundError:
            if read_only:
                raise IntegrityError(
                    "Original result mirror binding is missing"
                ) from None
            self._bind_empty_mirror(binding, expected)
        else:
            if (
                metadata.st_nlink != 1
                or metadata.st_size != len(expected)
                or binding.read_bytes() != expected
            ):
                raise IntegrityError("Result mirror belongs to another workload")
        if not read_only:
            self.mirrored_candidates.mkdir(mode=0o700, exist_ok=True)
            _sync_directory(self.mirror)
        _owned_subdirectory(self.mirrored_candidates, self.mirror)
        return retained, transform, seal

    def _bind_empty_mirror(self, binding: Path, expected: bytes) -> None:
        pending = binding.with_name(f".{binding.name}.tmp")
        if self.admitted or any(
            entry.name not in {".owner", pending.name}
            for entry in self.mirror.iterdir()
        ):
            raise IntegrityError("Original result mirror binding is missing")
        try:
            descriptor = os.open(
                pending,
                os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0),
                0o600,
            )
        except FileExistsError:
            info = _private(pending, directory=False)
            if info.st_nlink != 1 or info.st_size > len(expected):
                raise IntegrityError("Unsafe result mirror binding") from None
        else:
            os.close(descriptor)
        durable_write(binding, expected)

    @override
    def prepare_candidate(
        self, staged: Path, name: str, size: int, digest: str
    ) -> Path:
        primary = super().prepare_candidate(staged, name, size, digest)
        info = _private(primary, directory=False)
        if info.st_nlink != 2 or not os.path.samestat(
            info, _private(staged, directory=False)
        ):
            raise IntegrityError("Unsafe primary result candidate")
        mirror = self.mirrored_candidates / name
        _candidate(mirror)
        _install(mirror, _verified(primary, size, digest), size, digest, repair=False)
        self.verify(primary, size, digest)
        return primary

    def discard_uncommitted(self, candidate: Path) -> None:
        for path in (candidate, self.mirrored_candidates / candidate.name):
            path.unlink()
            _sync_directory(path.parent)

    def read_committed(
        self, name: str, entry: ManifestEntry, size: int, digest: str
    ) -> bytes:
        """Read the exact verified bytes of an authoritative candidate."""
        primary = self.candidates / name
        mirror = self.mirrored_candidates / name
        _candidate(primary, alias=self.results / output_filename(entry.relative_path))
        _candidate(mirror)
        data = _available(primary, size, digest) or _available(mirror, size, digest)
        if data is None:
            raise IntegrityError("Neither committed result copy verifies")
        return data

    def recover_replicas(
        self, committed: Mapping[str, tuple[ManifestEntry, int, str]]
    ) -> None:
        """Verify and repair only candidates selected by a complete serial ledger scan."""
        for directory in (self.candidates, self.results, self.mirrored_candidates):
            _private(directory, directory=True)
        self.audit_results(
            {output_filename(entry.relative_path) for entry, _, _ in committed.values()}
        )
        self.cleanup(self.candidates, set(committed))
        self.cleanup(self.mirrored_candidates, set(committed))
        for name, (entry, size, digest) in committed.items():
            self._recover_pair(name, output_filename(entry.relative_path), size, digest)

    def _recover_pair(self, name: str, output: str, size: int, digest: str) -> None:
        primary = self.candidates / name
        mirror = self.mirrored_candidates / name
        alias = self.results / output
        present_alias = _candidate(alias, alias=primary)
        _candidate(primary, alias=alias)
        _candidate(mirror)
        left = _available(primary, size, digest)
        right = _available(mirror, size, digest)
        if present_alias and (
            left is None
            or _available(alias, size, digest) is None
            or not alias.samefile(primary)
        ):
            alias.unlink()
            _sync_directory(self.results)
        if left is None and right is None:
            raise IntegrityError("Neither committed result copy verifies")
        if left is None and right is not None:
            _install(primary, right, size, digest, repair=True)
            _LOG.warning("Repaired a primary committed result from its verified mirror")
        if right is None and left is not None:
            _install(mirror, left, size, digest, repair=True)
            _LOG.warning("Repaired a committed result mirror from its verified primary")
