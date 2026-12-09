# Copyright (c) 2026 Hans Valerie
"""Own an independently capped Linux mount and its transactional history."""

import json
import os
import re
import sqlite3
from collections.abc import Generator
from contextlib import closing, contextmanager
from dataclasses import asdict, dataclass, replace
from importlib import import_module
from itertools import takewhile
from pathlib import Path
from time import monotonic, time
from typing import Protocol, TypedDict, cast
from uuid import uuid4

from tachyron.distributed.contracts import HISTORY_PAGE_LIMIT, RetentionError
from tachyron.remote.storage import durable_write

RETENTION_AGE = 14 * 24 * 60 * 60
CAPACITY = 128 * 2**20
RECORD_BYTES = 4096
_FILES = {"binding.json", ".binding.json.tmp", "history.db", "history.db-journal"}


class _Filesystem(Protocol):
    f_blocks: int
    f_frsize: int


class _Linux(Protocol):
    O_DIRECTORY: int
    O_NOFOLLOW: int

    def getuid(self) -> int: ...
    def major(self, device: int) -> int: ...
    def minor(self, device: int) -> int: ...
    def statvfs(self, path: Path) -> _Filesystem: ...


def _linux() -> _Linux:
    try:
        return cast("_Linux", import_module("posix"))
    except ImportError as error:
        raise RetentionError("storage_not_independently_capped") from error


class _Flock(Protocol):
    LOCK_EX: int
    LOCK_NB: int

    def flock(self, descriptor: int, flags: int) -> None: ...


class Binding(TypedDict):
    deployment_id: str
    profile: str
    store_id: str
    inode: int
    version: int


@dataclass(frozen=True)
class Watermark:
    """The committed sequence, retention frontier, and last observer scope."""

    sequence: int = 0
    pruned_through: int = 0
    age_removed: int = 0
    size_removed: int = 0
    bytes_used: int = 0
    age_clock: float = 0
    scope: str = ""
    clean: bool = False


def _mount_fields(root: Path) -> tuple[list[str], list[str]]:
    with Path("/proc/self/mountinfo").open(encoding="utf-8") as mounts:
        for line in mounts:
            left, right = line.split(" - ", 1)
            fields = left.split()
            target = re.sub(r"\\([0-7]{3})", lambda m: chr(int(m[1], 8)), fields[4])
            if target == str(root):
                return fields, right.split()
    raise RetentionError("storage_not_independently_capped")


def mount_budget(root: Path, protected: tuple[Path, ...]) -> int:
    """Verify a private, whole ext4 block-device mount before opening a store."""
    linux = _linux()
    stat = root.stat()
    if (
        root.resolve(strict=True) != root
        or stat.st_uid != linux.getuid()
        or stat.st_mode & 0o077
    ):
        raise RetentionError("storage_not_independently_capped")
    left, right = _mount_fields(root)
    device = f"{linux.major(stat.st_dev)}:{linux.minor(stat.st_dev)}"
    if left[2:4] != [device, "/"] or right[0] != "ext4":
        raise RetentionError("storage_not_independently_capped")
    _verify_protected_paths(root, stat.st_dev, protected)
    with Path(f"/sys/dev/block/{device}/size").open(encoding="ascii") as size:
        capacity = int(size.read(32).strip()) * 512
    usage = linux.statvfs(root)
    filesystem_bytes = usage.f_blocks * usage.f_frsize
    if not 16 * 2**20 <= filesystem_bytes <= capacity <= CAPACITY:
        raise RetentionError("storage_not_independently_capped")
    return filesystem_bytes // 3


def _verify_protected_paths(
    root: Path, device: int, protected: tuple[Path, ...]
) -> None:
    for path in protected:
        resolved = path.resolve(strict=True)
        for location in (Path(os.path.normpath(path.absolute())), resolved):
            if location.is_relative_to(root) or root.is_relative_to(location):
                raise RetentionError("storage_not_independently_capped")
        if resolved.stat().st_dev == device:
            raise RetentionError("storage_not_independently_capped")


def _binding(directory: Path, deployment: str, profile: str) -> Binding:
    database = directory / "history.db"
    path = directory / "binding.json"
    if not database.is_file() or not path.is_file():
        raise RetentionError("foreign_store")
    with path.open("rb") as source:
        value: object = json.loads(source.read(513))
    if not isinstance(value, dict):
        raise RetentionError("foreign_store")
    result = cast("Binding", value)
    if (
        set(result) != {"deployment_id", "profile", "store_id", "inode", "version"}
        or result["deployment_id"] != deployment
        or result["profile"] != profile
        or result["version"] != 1
        or result["inode"] != database.stat().st_ino
        or not isinstance(result["store_id"], str)
        or re.fullmatch(r"[0-9a-f]{32}", result["store_id"]) is None
    ):
        raise RetentionError("foreign_store")
    return result


def _private_files(directory: Path) -> tuple[Path, ...]:
    if not directory.is_dir() or directory.is_symlink():
        raise RetentionError("foreign_store")
    files: list[Path] = []
    for item in directory.iterdir():
        if item.name not in _FILES or item.is_symlink() or not item.is_file():
            raise RetentionError("foreign_store")
        stat = item.stat()
        if stat.st_uid != _linux().getuid() or stat.st_nlink != 1:
            raise RetentionError("foreign_store")
        files.append(item)
    return tuple(files)


def _connect(path: Path, budget: int, *, create: bool = False) -> sqlite3.Connection:
    mode = "rwc" if create else "rw"
    db = sqlite3.connect(f"{path.as_uri()}?mode={mode}", timeout=0.1, uri=True)
    try:
        db.execute("PRAGMA trusted_schema=OFF")
        if db.execute("PRAGMA journal_mode").fetchone() != ("delete",):
            raise RetentionError("foreign_store")
        db.execute("PRAGMA synchronous=EXTRA")
        db.execute("PRAGMA temp_store=MEMORY")
        size = int(db.execute("PRAGMA page_size").fetchone()[0])
        pages = budget // size
        if db.execute(f"PRAGMA max_page_count={pages}").fetchone() != (pages,):
            raise RetentionError("storage_capacity")
    except (sqlite3.Error, ValueError, RetentionError):
        db.close()
        raise
    return db


def _seed(path: Path, deployment: str, profile: str, budget: int) -> str:
    with closing(_connect(path, budget, create=True)) as db, db:
        db.execute("CREATE TABLE identity (binding TEXT NOT NULL)")
        db.execute("CREATE TABLE watermark (value TEXT NOT NULL)")
        db.execute(
            "CREATE TABLE records (sequence INTEGER PRIMARY KEY, "
            "retained REAL NOT NULL, charge INTEGER NOT NULL, record TEXT NOT NULL)"
        )
        binding: Binding = {
            "deployment_id": deployment,
            "profile": profile,
            "store_id": uuid4().hex,
            "inode": path.stat().st_ino,
            "version": 1,
        }
        encoded = json.dumps(binding, sort_keys=True)
        db.execute("INSERT INTO identity VALUES (?)", (encoded,))
        db.execute(
            "INSERT INTO watermark VALUES (?)", (json.dumps(asdict(Watermark())),)
        )
    return encoded


def _initialize(
    staging: Path,
    ready: Path,
    descriptor: int,
    deployment: str,
    profile: str,
    budget: int,
) -> None:
    if staging.exists() or staging.is_symlink():
        # This deployment-specific staging name is never used for live rows.
        for item in _private_files(staging):
            item.unlink()
        staging.rmdir()
    staging.mkdir(mode=0o700)
    encoded = _seed(staging / "history.db", deployment, profile, budget)
    durable_write(staging / "binding.json", encoded.encode("ascii"))
    staging.rename(ready)
    os.fsync(descriptor)


@contextmanager
def open_store(
    root: Path, deployment: str, profile: str, protected: tuple[Path, ...]
) -> Generator["Store"]:
    """Own and validate the private namespace before SQLite recovery can write."""
    if re.fullmatch(r"[0-9a-f]{32}", deployment) is None or profile not in {
        "batch",
        "stream",
    }:
        raise RetentionError("deployment_identity_unavailable")
    budget = mount_budget(root, protected)
    linux = _linux()
    flags = os.O_RDONLY | linux.O_DIRECTORY | linux.O_NOFOLLOW
    descriptor = os.open(root, flags)
    try:
        flock = cast("_Flock", import_module("fcntl"))
        try:
            flock.flock(descriptor, flock.LOCK_EX | flock.LOCK_NB)
        except BlockingIOError as error:
            raise RetentionError("store_busy") from error
        ready = root / "history"
        staging = root / f".initialize-{profile}-{deployment}"
        if any(
            p.name not in {"lost+found", ready.name, staging.name}
            for p in root.iterdir()
        ):
            raise RetentionError("foreign_store")
        if not ready.exists() and not ready.is_symlink():
            _initialize(staging, ready, descriptor, deployment, profile, budget)
        _private_files(ready)
        binding = _binding(ready, deployment, profile)
        with closing(_connect(ready / "history.db", budget)) as db:
            if db.execute("SELECT binding FROM identity").fetchall() != [
                (json.dumps(binding, sort_keys=True),)
            ]:
                raise RetentionError("foreign_store")
            yield Store(db, binding, budget // 2)
    finally:
        os.close(descriptor)


class Store:
    """Commit records and eviction metadata together on a single connection."""

    def __init__(
        self, db: sqlite3.Connection, binding: Binding, row_budget: int
    ) -> None:
        self.db = db
        self.binding = binding
        self.row_budget = row_budget
        raw = cast("tuple[str]", db.execute("SELECT value FROM watermark").fetchone())
        self.mark = Watermark(**json.loads(raw[0]))
        self.anchor = max(time(), self.mark.age_clock)
        self.anchor_mono = monotonic()
        self.age_clock = self.anchor

    def now(self) -> float:
        """Advance retention independently of observer scopes and backward UTC steps."""
        tick = monotonic()
        wall = time()
        estimate = self.anchor + tick - self.anchor_mono
        if wall > estimate:
            self.anchor, self.anchor_mono = wall, tick
        self.age_clock = max(self.age_clock, wall, estimate)
        return self.age_clock

    def _delete(
        self, mark: Watermark, rows: list[tuple[int, int]], *, age: bool
    ) -> Watermark:
        if not rows:
            return mark
        through = rows[-1][0]
        self.db.execute("DELETE FROM records WHERE sequence <= ?", (through,))
        return replace(
            mark,
            pruned_through=through,
            bytes_used=mark.bytes_used - sum(charge for _, charge in rows),
            age_removed=mark.age_removed + (len(rows) if age else 0),
            size_removed=mark.size_removed + (0 if age else len(rows)),
        )

    def _expire(self, mark: Watermark, now: float) -> Watermark:
        oldest = cast(
            "list[tuple[int, int, float]]",
            self.db.execute(
                "SELECT sequence,charge,retained FROM records ORDER BY sequence LIMIT 128"
            ).fetchall(),
        )
        cutoff = now - RETENTION_AGE
        expired = [
            (seq, charge)
            for seq, charge, _ in takewhile(lambda row: row[2] <= cutoff, oldest)
        ]
        return self._delete(mark, expired, age=True)

    def _make_room(self, mark: Watermark, charge: int) -> Watermark:
        excess = mark.bytes_used + charge - self.row_budget
        if excess <= 0:
            return mark
        rows = cast(
            "list[tuple[int, int]]",
            self.db.execute(
                "SELECT sequence,charge FROM records ORDER BY sequence LIMIT 64"
            ).fetchall(),
        )
        for count, (_, size) in enumerate(rows, start=1):
            excess -= size
            if excess <= 0:
                return self._delete(mark, rows[:count], age=False)
        raise RetentionError("storage_capacity")

    def expire(self) -> bool:
        """Make bounded progress pruning expired records even without observations."""
        now = self.now()
        age_removed = self.mark.age_removed
        with self.db:
            mark = self._expire(self.mark, now)
            if mark != self.mark:
                mark = replace(mark, age_clock=now)
                self.db.execute(
                    "UPDATE watermark SET value=?", (json.dumps(asdict(mark)),)
                )
        self.mark = mark
        return mark.age_removed - age_removed == 128

    def append(
        self,
        record: dict[str, object],
        *,
        scope: str | None = None,
        clean: bool = False,
    ) -> None:
        """Publish a record and any changed retention frontier atomically."""
        encoded = json.dumps(record, separators=(",", ":"), allow_nan=False)
        length = len(encoded.encode("utf-8"))
        if length > RECORD_BYTES:
            raise RetentionError("record_too_large")
        charge = length + 128
        now = self.now()
        with self.db:
            mark = self._make_room(self._expire(self.mark, now), charge)
            mark = replace(
                mark,
                sequence=mark.sequence + 1,
                bytes_used=mark.bytes_used + charge,
                age_clock=now,
                scope=scope or mark.scope,
                clean=clean,
            )
            self.db.execute(
                "INSERT INTO records VALUES (?,?,?,?)",
                (mark.sequence, now, charge, encoded),
            )
            self.db.execute("UPDATE watermark SET value=?", (json.dumps(asdict(mark)),))
        self.mark = mark

    def _page_cutoff(self) -> float:
        now = self.now()
        cutoff = now - RETENTION_AGE
        committed = self.mark.age_clock - RETENTION_AGE
        oldest = self.db.execute(
            "SELECT retained FROM records ORDER BY sequence LIMIT 1"
        ).fetchone()
        if oldest is None or oldest[0] > cutoff or cutoff <= committed:
            return cutoff
        if (
            self.db.execute(
                "SELECT 1 FROM records WHERE retained > ? AND retained <= ? LIMIT 1",
                (committed, cutoff),
            ).fetchone()
            is not None
        ):
            # Commit newly hidden history before the caller can observe the gap.
            mark = replace(self.mark, age_clock=now)
            with self.db:
                self.db.execute(
                    "UPDATE watermark SET value=?", (json.dumps(asdict(mark)),)
                )
            self.mark = mark
        return cutoff

    def page(self, after: int, limit: int, store_id: str | None) -> dict[str, object]:
        """Return bounded historical data without holding a read across HTTP sends."""
        if store_id is not None and store_id != self.binding["store_id"]:
            raise RetentionError("foreign_store")
        rows = cast(
            "list[tuple[int, str]]",
            self.db.execute(
                "SELECT sequence,record FROM records WHERE sequence > ? AND retained > ? "
                "ORDER BY sequence LIMIT ?",
                (after, self._page_cutoff(), min(limit, HISTORY_PAGE_LIMIT) + 1),
            ).fetchall(),
        )
        return {
            "version": 1,
            "kind": "historical",
            "deployment_id": self.binding["deployment_id"],
            "profile": self.binding["profile"],
            "store_id": self.binding["store_id"],
            "pruned_through": self.mark.pruned_through,
            "age_removed": self.mark.age_removed,
            "size_removed": self.mark.size_removed,
            "records": [
                {"sequence": seq, "observation": json.loads(row)}
                for seq, row in rows[:limit]
            ],
            "has_more": len(rows) > limit,
        }
