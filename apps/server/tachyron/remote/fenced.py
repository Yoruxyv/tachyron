# Copyright (c) 2026 Hans Valerie
"""Operator-controlled ownership and task fencing for fresh raw batches."""

import json
import re
from collections.abc import Callable, Generator, Sequence
from contextlib import contextmanager
from dataclasses import asdict, dataclass, replace
from hashlib import sha256
from pathlib import Path

from tachyron.processing.dataset import read_input
from tachyron.processing.models import DEFAULT_LIMITS
from tachyron.remote.ledger import _MAX_TASKS, Ledger, Task, _Result
from tachyron.remote.replica import _placement, _prepare_private_locks, _private
from tachyron.remote.storage import IntegrityError, Volume, durable_write, own_directory
from tachyron.remote.wire import IndeterminateError

_TABLE = "tachyron_batch.fenced_batch_v1"
_OWNER = -1
_MAX_GENERATION = 32
_READ = "SELECT slot AS ordinal, payload FROM tachyron_batch.fenced_batch_v1 WHERE batch_id = %s"
_OWNER_GUARD = "UPDATE tachyron_batch.fenced_batch_v1 SET payload = %s WHERE batch_id = %s AND slot = -1 IF payload = %s"
_INSERT = "INSERT INTO tachyron_batch.fenced_batch_v1 (batch_id, slot, payload) VALUES (%s, %s, %s) IF NOT EXISTS"
_UPDATE = "UPDATE tachyron_batch.fenced_batch_v1 SET payload = %s WHERE batch_id = %s AND slot = %s IF payload = %s"


class OwnershipError(ValueError):
    """Refuse an operator request with a credential-free explanation."""


@dataclass(frozen=True, slots=True)
class Handoff:
    """Exact retryable operator request using an expected generation and command ID."""

    previous: int
    operation: str

    @classmethod
    def parse(cls, value: str) -> "Handoff":
        """Parse the bounded canonical operation identifier."""
        match = re.fullmatch(r"(0|[1-9][0-9]?):([0-9a-f]{32})", value)
        if match is None:
            raise ValueError("Use PREVIOUS_GENERATION:NEW_32_HEX_OPERATION_ID")
        previous = int(match[1])
        if previous >= _MAX_GENERATION:
            raise ValueError("Fenced coordinator generation limit reached")
        return cls(previous, match[2])

    def encode(self) -> bytes:
        """Serialize the protected local intent."""
        return f"{self.previous}:{self.operation}".encode()


@dataclass(frozen=True, slots=True)
class Owner:
    """Exact Cassandra guard. The operation also identifies the replacement owner."""

    generation: int
    operation: str
    previous_operation: str
    seal: str
    active: bool = False

    def encode(self) -> str:
        """Serialize the full guard and immutable audit value."""
        return json.dumps(asdict(self), sort_keys=True, separators=(",", ":"))

    @classmethod
    def decode(cls, value: str) -> "Owner":
        """Reject malformed durable authority instead of scheduling under it."""
        owner = cls(**json.loads(value))
        if (
            type(owner.generation) is not int
            or not 1 <= owner.generation <= _MAX_GENERATION
            or type(owner.active) is not bool
            or not re.fullmatch("[0-9a-f]{32}", owner.operation)
            or not re.fullmatch("[0-9a-f]{64}", owner.seal)
            or (owner.generation == 1 and owner.previous_operation != "")
            or (
                owner.generation > 1
                and not re.fullmatch("[0-9a-f]{32}", owner.previous_operation)
            )
        ):
            raise IntegrityError("Invalid fenced coordinator ownership record")
        return owner


def _applied(reply: _Result) -> bool:
    # Text CQL batches use SimpleStatement. A refusal can contain multiple rows.
    rows = reply.current_rows
    if not rows or reply.column_names[:1] != ["[applied]"] or not rows[0]:
        raise IndeterminateError("Missing conditional result")
    applied = rows[0][0]
    if type(applied) is not bool or any(
        not row or row[0] is not applied for row in rows
    ):
        raise IndeterminateError("Inconsistent conditional result")
    return applied


@contextmanager
def own_fenced_volume(path: Path) -> Generator[Volume, None, None]:
    """Hold the private original mount lock for the entire coordinator lifetime."""
    placement = _placement(path)
    _prepare_private_locks(path)
    identity = sha256(
        f"{placement.device}\n{placement.origin}\n{placement.inode}".encode()
    ).hexdigest()
    with own_directory(path) as root:
        yield Volume(root, fence_identity=identity)


_RecordPair = tuple[str | None, str | None]


class FencedLedger:
    """One bounded workload partition with same-Paxos owner and task authorization."""

    def __init__(self, base: Ledger, root: Path, handoff: Handoff):
        self.base = base
        self.intent = root / "fenced-handoff"
        self.handoff = handoff
        self.owner: Owner | None = None
        self.batch: str | None = None

    def _pair(self, batch: str, slot: int) -> _RecordPair:
        rows = self.base._read(f"{_READ} AND slot IN (-1, %s)", batch, slot)
        values = {row.ordinal: row.payload for row in rows}
        return values.get(_OWNER), values.get(slot)

    def _conditional(
        self,
        query: str,
        parameters: Sequence[str | int],
        read: Callable[[], _RecordPair],
        before: _RecordPair,
        after: _RecordPair,
    ) -> None:
        for _ in range(2):
            try:
                if _applied(self.base._execute(query, *parameters)):
                    return
            except (*self.base._failures, IndeterminateError):
                # The driver can lose the reply after Paxos applied all conditions.
                pass
            observed = read()
            if observed == after:
                return
            if observed != before:
                raise IndeterminateError(
                    "Fenced coordinator authority or revision changed"
                )
        raise IndeterminateError("Fenced coordinator could not establish authority")

    def _save_intent(self, current: Owner | None) -> None:
        requested = self.handoff.encode()
        try:
            info = _private(self.intent, directory=False)
        except FileNotFoundError:
            if current is not None:
                raise IntegrityError(
                    "Fenced coordinator handoff intent is missing"
                ) from None
        else:
            if info.st_nlink != 1 or info.st_size > 35:
                raise IntegrityError("Invalid fenced coordinator handoff intent")
            saved = read_input(self.intent.parent, self.intent.name, DEFAULT_LIMITS)
            if saved == requested:
                return
            if (
                current is None
                or not current.active
                or saved != Handoff(current.generation - 1, current.operation).encode()
            ):
                raise OwnershipError(
                    "Reconcile the retained fenced handoff before replacing it"
                )
        durable_write(self.intent, requested, private=True)

    def _advance(
        self, batch: str, seal: str, current: Owner | None, retained: _RecordPair
    ) -> Owner:
        requested = self.handoff
        generation = requested.previous + 1
        if current is not None and current.seal != seal:
            raise IntegrityError("Fenced coordinator seal differs from Cassandra")
        if current is not None and current.operation == requested.operation:
            if current.generation != generation or current.active:
                raise OwnershipError(
                    f"Fenced generation {current.generation} already activated or has a different request"
                )
            if retained != (current.encode(), current.encode()):
                raise IntegrityError("Fenced handoff audit differs from authority")
            self._save_intent(current)
            return current

        before = current.encode() if current is not None else None
        actual = current.generation if current is not None else 0
        if actual != requested.previous or (current is not None and not current.active):
            raise OwnershipError(
                f"Fenced coordinator current generation is {actual}; reconcile the retained request"
            )
        used = self.base._read(
            f"{_READ} AND slot < -1 LIMIT %s", batch, _MAX_GENERATION + 1
        )
        if len(used) != actual:
            raise IntegrityError("Fenced ownership audit is incomplete")
        if any(
            Owner.decode(row.payload).operation == requested.operation for row in used
        ):
            raise OwnershipError(
                "Fenced operation ID is already in the ownership audit"
            )

        self._save_intent(current)
        transfer = Owner(
            generation, requested.operation, current.operation if current else "", seal
        )
        encoded = transfer.encode()
        audit = -generation - 1
        if before is None:
            query, params = _INSERT, (batch, _OWNER, encoded)
        else:
            query, params = _OWNER_GUARD, (encoded, batch, before)
        self._conditional(
            f"BEGIN BATCH {query}; {_INSERT}; APPLY BATCH",
            (*params, batch, audit, encoded),
            lambda: self._pair(batch, audit),
            (before, None),
            (encoded, encoded),
        )
        return transfer

    def admit(self, batch: str, seal: str, *, resume: bool) -> None:
        """Reserve the legacy batch ID, reconcile takeover, and activate exactly once."""
        if self.batch is not None:
            raise OwnershipError("Fenced ledger already selected a workload")
        # Both versions acquire the legacy batch-id row with IF NOT EXISTS. An
        # older binary therefore cannot use this identity from a different volume.
        self.base.admit(batch, f"fenced:{seal}", resume=resume)
        try:
            self.base._execute(
                f"CREATE TABLE IF NOT EXISTS {_TABLE} ("
                "batch_id text, slot int, payload text, PRIMARY KEY (batch_id, slot))",
                timeout=15,
            )
        except self.base._failures as error:
            raise IndeterminateError("Fenced coordinator schema unavailable") from error

        audit = -self.handoff.previous - 2
        current, history = self._pair(batch, audit)
        if current is None and resume:
            raise IntegrityError("Retained fenced workload has no Cassandra owner")
        owner = Owner.decode(current) if current is not None else None
        reserved = self._advance(batch, seal, owner, (current, history))
        inactive = reserved.encode()
        active = replace(reserved, active=True)
        self._conditional(
            _OWNER_GUARD,
            (active.encode(), batch, inactive),
            lambda: self._pair(batch, audit),
            (inactive, inactive),
            (active.encode(), inactive),
        )
        self.owner = active
        self.batch = batch

    def _guard(self, batch: str) -> str:
        if self.owner is None or batch != self.batch:
            raise IndeterminateError("Fenced coordinator has no active authority")
        return self.owner.encode()

    def recover(self, batch: str, count: int, *, resume: bool) -> dict[int, Task]:
        """Read and recover the original bounded task roster at local serial."""
        if not 1 <= count <= _MAX_TASKS:
            raise ValueError("Distributed batch must have 1-1000 tasks")
        rows = self.base._read(
            f"{_READ} AND slot >= -1 LIMIT %s", batch, _MAX_TASKS + 2
        )
        values = {row.ordinal: row.payload for row in rows}
        if values.pop(_OWNER, None) != self._guard(batch):
            raise IndeterminateError("Fenced coordinator ownership changed")
        if any(not 0 <= ordinal < count for ordinal in values):
            raise IntegrityError("Fenced ledger task lies outside the sealed roster")
        tasks = {
            ordinal: Task(**json.loads(payload)) for ordinal, payload in values.items()
        }
        missing = set(range(count)) - tasks.keys()
        if missing and resume:
            raise IntegrityError("Previously admitted fenced task is missing")
        for ordinal in sorted(missing):
            task = Task()
            self.write(batch, ordinal, None, task)
            tasks[ordinal] = task
        return tasks

    def write(self, batch: str, ordinal: int, before: Task | None, after: Task) -> None:
        """Compare the active owner and exact task revision in one Paxos decision."""
        owner = self._guard(batch)
        encoded = after.encode()
        previous = before.encode() if before is not None else None
        if not 0 <= ordinal < _MAX_TASKS:
            raise ValueError("Invalid fenced task ordinal")
        if previous is None:
            query, params = _INSERT, (batch, ordinal, encoded)
        else:
            query, params = _UPDATE, (encoded, batch, ordinal, previous)
        self._conditional(
            f"BEGIN BATCH {_OWNER_GUARD}; {query}; APPLY BATCH",
            (owner, batch, owner, *params),
            lambda: self._pair(batch, ordinal),
            (owner, previous),
            (owner, encoded),
        )

    def read_task(self, batch: str, ordinal: int) -> Task:
        """Read a task with its owner from the same serial partition snapshot."""
        owner, task = self._pair(batch, ordinal)
        if owner != self._guard(batch) or task is None:
            raise IndeterminateError("Fenced coordinator cannot verify task authority")
        return Task(**json.loads(task))

    def verify_owner(self, batch: str) -> None:
        """Confirm the owner before publishing a local cancellation intent."""
        rows = self.base._read(f"{_READ} AND slot = -1", batch)
        if len(rows) != 1 or rows[0].payload != self._guard(batch):
            raise IndeterminateError("Fenced coordinator cannot verify ownership")
