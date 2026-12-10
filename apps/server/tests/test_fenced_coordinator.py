# Copyright (c) 2026 Hans Valerie
"""Deterministic regression tests for conditional ownership and sealed admission."""

import stat
import sys
from collections.abc import Sequence
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from typing import cast

import pytest
from PIL import Image

from tachyron.processing import DatasetManifest, TransformConfig, build_manifest
from tachyron.remote import wire
from tachyron.remote.fenced import (
    FencedLedger,
    Handoff,
    Owner,
    OwnershipError,
    _applied,
)
from tachyron.remote.ledger import Ledger, Task, _Result
from tachyron.remote.storage import Volume

_BATCH = "1" * 32
_SEAL = "2" * 64
_FIRST = Handoff(0, "a" * 32)
_SECOND = Handoff(1, "b" * 32)
_native_storage = pytest.mark.skipif(
    sys.platform != "linux", reason="Linux durable volume"
)


class _Memory:
    """Model one partition with injectable Cassandra result loss."""

    _failures = (TimeoutError,)

    def __init__(self) -> None:
        self.rows: dict[int, str] = {}
        self.anchor = ""
        self.lost: str | None = None
        self.read_available = True

    def admit(self, batch: str, seal: str, *, resume: bool) -> None:
        assert batch == _BATCH
        if self.anchor:
            assert seal == self.anchor
        else:
            assert not resume
            self.anchor = seal

    def _read(self, query: str, *params: str | int) -> list[SimpleNamespace]:
        if not self.read_available:
            raise wire.IndeterminateError("Cassandra authority unavailable")
        assert params[0] == _BATCH

        def condition(slot: int) -> bool:
            if " IN " in query:
                return slot in (-1, params[1])
            if "slot >= -1" in query:
                return slot >= -1
            if "slot < -1" in query:
                return slot < -1
            return slot == -1

        return [
            SimpleNamespace(ordinal=slot, payload=value)
            for slot, value in self.rows.items()
            if condition(slot)
        ]

    def _execute(self, query: str, *params: str | int, timeout: float = 0.8) -> _Result:
        assert timeout > 0
        if query.startswith("CREATE"):
            return _reply(True)
        if query.startswith("BEGIN BATCH INSERT"):
            batch, ordinal, value, same_batch, audit_slot, audit = params
            assert batch == same_batch == _BATCH
            assert isinstance(ordinal, int)
            assert isinstance(audit_slot, int)
            assert isinstance(value, str)
            assert isinstance(audit, str)
            assert ordinal == -1
            if ordinal in self.rows or audit_slot in self.rows:
                return _reply(False, False)
            self.rows[ordinal], self.rows[audit_slot] = value, audit
        else:
            value, batch, expected, *suffix = params
            assert batch == _BATCH
            assert isinstance(value, str)
            if self.rows[-1] != expected:
                return _reply(False, False)
            if not suffix:
                self.rows[-1] = value
            else:
                self._write_second(query, suffix, value)
        owner = Owner.decode(self.rows[-1])
        if self.lost == ("active" if owner.active else "reserved"):
            self.lost = None
            raise TimeoutError("Committed but acknowledgement lost")
        return _reply(True)

    def _write_second(
        self, query: str, suffix: Sequence[str | int], owner: str
    ) -> None:
        if "IF NOT EXISTS" in query:
            batch, ordinal, value = suffix
            assert ordinal not in self.rows
        else:
            value, batch, ordinal, expected = suffix
            assert self.rows[cast("int", ordinal)] == expected
        assert batch == _BATCH
        assert isinstance(ordinal, int)
        assert isinstance(value, str)
        self.rows[-1], self.rows[ordinal] = owner, value

    def open(self, root: Path, request: Handoff) -> FencedLedger:
        return FencedLedger(cast("Ledger", self), root, request)


def _reply(*states: bool) -> _Result:
    return cast(
        "_Result",
        SimpleNamespace(
            column_names=["[applied]"], current_rows=[(state,) for state in states]
        ),
    )


@_native_storage
@pytest.mark.parametrize("phase", ["reserved", "active"])
def test_handoff_recovers_exact_lost_cas_and_never_reuses_active_generation(
    tmp_path: Path, phase: str
) -> None:
    database = _Memory()
    database.lost = phase
    first = database.open(tmp_path, _FIRST)
    first.admit(_BATCH, _SEAL, resume=False)
    assert stat.S_IMODE(first.intent.stat().st_mode) == 0o600
    expected = Owner(1, _FIRST.operation, "", _SEAL, active=True)
    assert first.owner == expected
    assert Owner.decode(database.rows[-2]) == replace(expected, active=False)
    with pytest.raises(OwnershipError, match="already activated"):
        database.open(tmp_path, _FIRST).admit(_BATCH, _SEAL, resume=True)


@_native_storage
def test_stale_ledger_refuses_current_task_revision_after_transfer(
    tmp_path: Path,
) -> None:
    database = _Memory()
    original = database.open(tmp_path, _FIRST)
    original.admit(_BATCH, _SEAL, resume=False)
    tasks = original.recover(_BATCH, 17, resume=False)
    replacement = database.open(tmp_path, _SECOND)
    replacement.admit(_BATCH, _SEAL, resume=True)
    assert replacement.recover(_BATCH, 17, resume=True) == tasks
    for ordinal in (0, 16):
        with pytest.raises(wire.IndeterminateError, match="authority"):
            original.write(
                _BATCH, ordinal, tasks[ordinal], Task(revision=1, state="active")
            )
    assert replacement.recover(_BATCH, 17, resume=True) == tasks
    assert replacement.owner == Owner(
        2, _SECOND.operation, _FIRST.operation, _SEAL, True
    )


@_native_storage
def test_pending_transfer_refuses_other_operation_and_absent_quorum(
    tmp_path: Path,
) -> None:
    database = _Memory()
    initial = database.open(tmp_path, _FIRST)
    initial.admit(_BATCH, _SEAL, resume=False)
    initial.intent.write_bytes(_SECOND.encode())
    different = database.open(tmp_path, Handoff(1, "c" * 32))
    with pytest.raises(OwnershipError, match="retained fenced handoff"):
        different.admit(_BATCH, _SEAL, resume=True)

    database.read_available = False
    with pytest.raises(wire.IndeterminateError, match="Cassandra authority"):
        database.open(tmp_path, _SECOND).admit(_BATCH, _SEAL, resume=True)
    assert Owner.decode(database.rows[-1]).generation == 1
    assert initial.intent.read_bytes() == _SECOND.encode()


@_native_storage
def test_fenced_seal_refuses_legacy_or_other_mount(tmp_path: Path) -> None:
    data, state = tmp_path / "source", tmp_path / "state"
    data.mkdir()
    state.mkdir()
    Image.new("RGB", (4, 4), "blue").save(data / "sample.png")
    manifest, config = build_manifest(data), wire.transform(wire.PIPELINE)
    volume = Volume(state, fence_identity="original")
    _, _, expected = volume.seal(_BATCH, manifest, config)
    assert (
        Volume(state, fence_identity="original").seal(_BATCH, None, None)[2] == expected
    )
    for other in (None, "copied"):
        with pytest.raises(ValueError, match="incompatible identity"):
            Volume(state, fence_identity=other).seal(_BATCH, None, None)


def test_conditional_result_rejects_mixed_evidence() -> None:
    assert not _applied(_reply(False, False))
    with pytest.raises(wire.IndeterminateError, match="Inconsistent"):
        _applied(_reply(False, True))


@_native_storage
def test_interrupted_staging_resumes_only_with_same_identity(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    data, state = tmp_path / "source", tmp_path / "state"
    data.mkdir()
    state.mkdir()
    Image.new("RGB", (4, 4), "blue").save(data / "sample.png")
    manifest, config = build_manifest(data), wire.transform(wire.PIPELINE)
    volume = Volume(state, fence_identity="original")

    def interrupted(
        _batch: str, _manifest: DatasetManifest, _config: TransformConfig
    ) -> bytes:
        raise OSError("Interrupted after binding the volume")

    with monkeypatch.context() as patches:
        patches.setattr(volume, "_stage_inputs", interrupted)
        with pytest.raises(OSError, match="after binding"):
            volume.seal(_BATCH, manifest, config)
    with pytest.raises(ValueError, match="Expecting value"):
        Volume(state).seal(_BATCH, manifest, config)
    with pytest.raises(ValueError, match="another batch"):
        Volume(state, fence_identity="different").seal(_BATCH, manifest, config)
    assert volume.seal(_BATCH, manifest, config)[0].sha256 == manifest.sha256
