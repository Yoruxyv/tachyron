# Copyright (c) 2026 Hans Valerie
"""Regression checks for mount aliases and historical result selection."""

import sys
from pathlib import Path
from types import SimpleNamespace
from typing import cast
from unittest.mock import Mock

import pytest

from tachyron.processing import build_manifest
from tachyron.remote import replica, wire
from tachyron.remote.durable import read_replicated_result
from tachyron.remote.ledger import Ledger, Task
from tachyron.remote.storage import IntegrityError, Volume


@pytest.mark.parametrize(
    ("mount", "path", "inode"),
    [
        ("15", "/alt", 22),
        ("16", "/storage", 22),
        ("16", "/storage/child", 22),
        ("16", "/alt", 11),
    ],
)
def test_rejects_second_mount_of_the_same_backing_namespace(
    mount: str, path: str, inode: int
) -> None:
    with pytest.raises(IntegrityError, match="overlap"):
        replica._distinct(
            replica.Placement("15", "1:0", Path("/storage"), 11),
            replica.Placement(mount, "1:0", Path(path), inode),
        )


def test_distinct_mounts_may_share_an_ext4_device() -> None:
    replica._distinct(
        replica.Placement("15", "1:0", Path("/primary"), 11),
        replica.Placement("16", "1:0", Path("/replica"), 22),
    )


@pytest.mark.parametrize("unavailable", [False, True])
def test_export_requires_a_serial_success_before_reading_bytes(
    unavailable: bool,
) -> None:
    read = Mock()
    volume = cast(
        "replica.ReplicatedVolume",
        SimpleNamespace(
            admitted=True,
            seal=Mock(return_value=(SimpleNamespace(entries=[object()]), None, "seal")),
            read_committed=read,
        ),
    )
    serial = Mock(return_value=Task())
    if unavailable:
        serial.side_effect = wire.IndeterminateError("Ledger unavailable")
    ledger = cast("Ledger", SimpleNamespace(admit=Mock(), read_task=serial))
    with pytest.raises(wire.IndeterminateError if unavailable else IntegrityError):
        read_replicated_result(ledger, volume, "job", 0)
    read.assert_not_called()


@pytest.mark.skipif(
    sys.platform != "linux", reason="Native private files and directory fsync"
)
def test_single_copy_and_replica_seals_cannot_be_rebound(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    primary, mirror, source = (
        tmp_path / name for name in ("state", "mirror", "source")
    )
    for root in (primary, mirror, source):
        root.mkdir(mode=0o700)
    (source / "input").write_bytes(b"fixture")
    monkeypatch.setattr(replica, "_owned_subdirectory", Mock())
    manifest = build_manifest(source)
    config = wire.transform(wire.PIPELINE)
    volume = Volume(primary)
    original = volume.seal("job", manifest, config)
    replica_volume = replica.ReplicatedVolume(primary, mirror, "first")
    with pytest.raises(ValueError, match="incompatible"):
        replica_volume.seal("job", None, None)
    assert set(mirror.iterdir()) == set()
    assert volume.seal("job", None, None) == original
    (primary / "seal.json").unlink()
    initial = replica_volume.seal("job", manifest, config)
    assert (mirror / "result-binding").stat().st_mode & 0o077 == 0
    assert replica_volume.seal("job", None, None) == initial
    with pytest.raises(ValueError, match="incompatible"):
        volume.seal("job", None, None)
    alternate = replica.ReplicatedVolume(primary, mirror, "second")
    with pytest.raises(ValueError, match="incompatible"):
        alternate.seal("job", None, None)
