# Copyright (c) 2026 Hans Valerie
"""Exercise recovery integrity against a sealed volume and terminal task roster."""

import sys
from hashlib import sha256
from pathlib import Path
from unittest.mock import Mock

import pytest
from PIL import Image

from tachyron.processing import TransformConfig, build_manifest
from tachyron.processing.processor import output_filename
from tachyron.remote import recovery, storage
from tachyron.remote.ledger import Task
from tachyron.remote.storage import IntegrityError, Volume


@pytest.mark.parametrize("mode", ["batch", "stream"])
@pytest.mark.parametrize("extra", [None, "unreferenced.png", "failed.png"])
def test_recovery_audits_exposed_results(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, mode: str, extra: str | None
) -> None:
    if sys.platform == "win32":
        # The recovery volume is Linux-only. Exercise file integrity on NTFS too.
        monkeypatch.setattr(storage, "_sync_directory", Mock(return_value=None))

    identity = "a" * 32
    state = tmp_path / "state"
    workload = state if mode == "batch" else state / "events" / identity
    workload.mkdir(parents=True)
    monkeypatch.setattr(recovery, "ROOT", state)
    source = tmp_path / "source"
    source.mkdir()
    with Image.new("RGB", (8, 8), "red") as image:
        image.save(source / "committed.png")
    (source / "failed.png").write_bytes(b"invalid image")

    volume = Volume(workload)
    manifest, _, seal = volume.seal(
        identity, build_manifest(source), TransformConfig(8, 8)
    )
    volume.mark_admitted()
    committed, failed = manifest.entries
    data = (source / committed.relative_path).read_bytes()
    digest = sha256(data).hexdigest()
    fence = "b" * 32
    candidate = volume.candidates / f"0-1-{fence}.png"
    candidate.write_bytes(data)
    (volume.results / output_filename(committed.relative_path)).write_bytes(data)
    succeeded = Task(
        revision=1,
        attempt=1,
        state="succeeded",
        fence=fence,
        size=len(data),
        digest=digest,
    )
    unsuccessful = Task(revision=1, state="image_failed")
    logical: recovery.Logical = {
        "batches": [{"batch_id": identity, "payload": seal}],
        "tasks": [
            {
                "batch_id": identity,
                "shard": ordinal,
                "ordinal": ordinal,
                "payload": task.encode(),
            }
            for ordinal, task in enumerate((succeeded, unsuccessful))
        ],
    }

    if extra is None:
        recovery.validate_state(mode, logical)
    else:
        relative = failed.relative_path if extra == "failed.png" else extra
        unexpected = volume.results / output_filename(relative)
        unexpected.write_bytes(data)
        with pytest.raises(IntegrityError, match="unreferenced result"):
            recovery.validate_state(mode, logical)
        assert unexpected.read_bytes() == data
