# Copyright (c) 2026 Hans Valerie
"""Guarded offline handoff and archive path regressions."""

import io
import tarfile
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from typing import BinaryIO, cast
from unittest.mock import Mock

import pytest

from scripts import compose_launch as launch
from scripts import deployment_ownership as ownership
from scripts import recovery_authority as authority
from scripts import recovery_site
from scripts.compose_preflight import PreflightError, UsageError, compose_command
from scripts.recovery_archive import verify_tar
from scripts.recovery_site import _dependencies_ready

_SOURCE = authority.Recovery(
    "0" * 32, "stream", "local-engine", "original", "replacement", "a" * 64, "b" * 64
)
_READY = replace(
    _SOURCE,
    phase="ready",
    manifest="c" * 64,
    target_selection="d" * 64,
    target_resources="e" * 64,
)


@pytest.mark.parametrize(
    "phase",
    ["capturing", "captured", "retiring", "retired", "restoring", "ready", "active"],
)
def test_every_recovery_phase_refuses_source_lifecycle(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, phase: str
) -> None:
    source = tmp_path / "original.json"
    monkeypatch.setattr(
        authority,
        "read_source",
        Mock(
            return_value=replace(
                _READY if phase in {"restoring", "ready", "active"} else _SOURCE,
                phase=phase,
                manifest=None if phase == "capturing" else "c" * 64,
            )
        ),
    )
    with pytest.raises(PreflightError, match="Source startup is refused"):
        authority.require_active(source)


def test_target_activation_binds_completed_receipt(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    target = tmp_path / "replacement.json"
    monkeypatch.setattr(authority, "read_source", Mock(return_value=None))
    reader = Mock(return_value=_READY)
    monkeypatch.setattr(authority, "read_target", reader)
    with pytest.raises(PreflightError, match="cannot start"):
        authority.require_active(target)
    reader.return_value = replace(_READY, phase="active")
    ownership.reserve(target, "d" * 64)
    with pytest.raises(PreflightError, match="differs from"):
        authority.require_active(target)
    ownership.complete(target, "d" * 64, "e" * 64)
    authority.require_active(target)


def test_copied_target_link_cannot_activate_another_project(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        authority,
        "_record",
        Mock(
            return_value={
                "source": "original",
                "operation": _READY.operation,
            }
        ),
    )
    monkeypatch.setattr(authority, "read_source", Mock(return_value=_READY))
    with pytest.raises(PreflightError, match="no matching source release"):
        authority.read_target(tmp_path / "unrelated.json")


def test_raw_stream_owns_idle_stock_tools_without_dashboard(tmp_path: Path) -> None:
    _, plan, _, _ = launch.parse(
        [
            "start",
            "--raw",
            "--mode",
            "stream",
            "--project",
            "example",
            "--config-dir",
            str(tmp_path),
        ]
    )
    args, _ = compose_command(plan, ([], {}))
    assert plan.raw_owned
    assert not plan.dashboard
    assert args.count("stream-tools") == 1
    with pytest.raises(UsageError):
        launch.parse(
            [
                "start",
                "--raw",
                "--mode",
                "batch",
                "--project",
                "example",
                "--config-dir",
                str(tmp_path),
                "--storage-fourth",
            ]
        )


def payload(name: str, kind: bytes = tarfile.REGTYPE, link: str = "") -> BinaryIO:
    data = io.BytesIO()
    with tarfile.open(fileobj=data, mode="w") as archive:
        root = tarfile.TarInfo(".")
        root.type = tarfile.DIRTYPE
        archive.addfile(root)
        child = tarfile.TarInfo(name)
        child.type = kind
        child.linkname = link
        archive.addfile(child)
    return cast("BinaryIO", data)


@pytest.mark.parametrize(
    ("name", "kind", "link"),
    [
        ("/outside", tarfile.REGTYPE, ""),
        ("../.owner", tarfile.REGTYPE, ""),
        (".owner", tarfile.SYMTYPE, "/etc/shadow"),
        (".owner", tarfile.LNKTYPE, "../foreign"),
        ("authorization.conf", tarfile.REGTYPE, ""),
    ],
)
def test_restore_archive_refuses_invalid_scope_and_aliases(
    name: str, kind: bytes, link: str
) -> None:
    with pytest.raises(ValueError, match=r"archive|file"):
        verify_tar(payload(name, kind, link), "outbox")
    assert verify_tar(payload(".pipeline"), "outbox").bytes > 0


def test_offline_readiness_ignores_only_stopped_application_services() -> None:
    database = {"Service": "db1", "State": "running", "Health": "starting"}
    worker = {"Service": "worker1", "State": "exited", "Health": ""}
    roles = {"db1"}
    assert not _dependencies_ready([database, worker], roles)
    database["Health"] = "healthy"
    assert _dependencies_ready([database, worker], roles)
    worker["State"] = "running"
    with pytest.raises(PreflightError, match="An application service started"):
        _dependencies_ready([database, worker], roles)


def test_terminal_restore_resumes_storage_only(monkeypatch: pytest.MonkeyPatch) -> None:
    deployment = cast(
        "launch.OwnedDeployment",
        SimpleNamespace(
            plan=SimpleNamespace(raw_owned=True, mode="batch", project="replacement")
        ),
    )
    monkeypatch.setattr(
        ownership, "receipt_path", Mock(return_value=Path("replacement.json"))
    )
    read = Mock(return_value=None)
    monkeypatch.setattr(authority, "read_target", read)
    site = Mock()
    monkeypatch.setattr(recovery_site, "Site", Mock(return_value=site))
    assert not launch.resume_terminal_restore(deployment)
    read.return_value = replace(_READY, phase="active", mode="batch")
    assert launch.resume_terminal_restore(deployment)
    site.start_dependencies.assert_called_once_with()
