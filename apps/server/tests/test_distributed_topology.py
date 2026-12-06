# Copyright (c) 2026 Hans Valerie
"""Tests for snapshot binding and cross-container sample rejection."""

import json
from pathlib import Path
from types import SimpleNamespace
from typing import cast

import pytest

from tachyron.distributed import topology
from tachyron.distributed.resources import Cgroup

_PROJECT = "example-batch"
_DEPLOYMENT = "a" * 32
_OBSERVER = "b" * 32
_WORKER = "c" * 32
_CONTAINER = "d" * 64
_BOOT = "e" * 36


def _container(identity: str) -> dict[str, object]:
    return {
        "container_id": identity,
        "state": "running",
        "started_at": "2026-12-06T00:00:00Z",
        "networks": ["storage"],
    }


def _snapshot() -> dict[str, object]:
    return {
        "version": 1,
        "project": _PROJECT,
        "profile": "batch",
        "deployment_id": _DEPLOYMENT,
        "observer_scope": _OBSERVER,
        "captured_at": 100.0,
        "services": {
            "db1": [
                {
                    **_container(_CONTAINER),
                    "lifetime": {"boot": _BOOT, "start_ticks": 12},
                }
            ],
            "worker1": [
                {
                    **_container("f" * 64),
                    "worker_incarnation": _WORKER,
                    "networks": ["workers"],
                }
            ],
        },
    }


def _view(root: Path, *, sampled_container: str = _CONTAINER[:12]) -> dict[str, object]:
    sample: dict[str, object] = {
        "mode": "batch",
        "clock_scope": _OBSERVER,
        "state": "running",
        "ledger_status": "observed",
        "ledger_age_seconds": 1.0,
        "workers": (
            SimpleNamespace(
                identity="worker1", last_contact_age_seconds=0.2, incarnation=_WORKER
            ),
        ),
        "rows": [SimpleNamespace(state="succeeded", worker="worker1")],
    }
    cgroup = Cgroup(_BOOT, 12, 1, 100, 1, 2048, None, None, 1, sampled_container)
    return topology.topology_view(
        _PROJECT,
        _DEPLOYMENT,
        sample,
        [
            {
                "node": "db1",
                "current": cgroup,
                "memory_bytes": 2048,
                "status": "observed",
            }
        ],
        ("db1",),
        root=root,
    )


def _write(root: Path, payload: dict[str, object]) -> None:
    (root / "snapshot.json").write_text(json.dumps(payload), encoding="utf-8")


@pytest.mark.parametrize(
    ("update", "expected"),
    [
        ({"captured_at": 60.0}, "stale"),
        ({"observer_scope": "1" * 32}, "conflicting"),
        ({"deployment_id": "1" * 32}, "conflicting"),
        ({"project": "another-project"}, "conflicting"),
        ({"profile": "stream"}, "conflicting"),
    ],
)
def test_scope_blocks_current_resource_and_worker_evidence(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    update: dict[str, object],
    expected: str,
) -> None:
    monkeypatch.setattr(topology, "time", lambda: 101.0)
    _write(tmp_path, {**_snapshot(), **update})
    view = _view(tmp_path)
    assert view["status"] == expected
    assert view["resources"] == [{"node": "db1", "status": "lifetime unavailable"}]
    assert view["participation"] == [
        {"worker": "worker1", "matching_service": "unavailable", "successful_rows": 1}
    ]


def test_container_identity_gates_current_resources_and_worker_link(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(topology, "time", lambda: 101.0)
    payload = _snapshot()
    _write(tmp_path, payload)
    view = _view(tmp_path)
    assert view["status"] == "observed"
    assert view["resources"] == [
        {"node": "db1", "status": "observed", "memory_bytes": 2048}
    ]
    assert view["participation"] == [
        {"worker": "worker1", "matching_service": "matched", "successful_rows": 1}
    ]
    assert _view(tmp_path, sampled_container="a" * 12)["resources"] == [
        {"node": "db1", "status": "lifetime mismatch"}
    ]
    services = cast("dict[str, list[dict[str, object]]]", payload["services"])
    services["worker1"][0]["worker_incarnation"] = "1" * 32
    _write(tmp_path, payload)
    assert _view(tmp_path)["participation"] == [
        {"worker": "worker1", "matching_service": "conflicting", "successful_rows": 1}
    ]
    services["worker1"][0]["worker_incarnation"] = _WORKER
    services["worker1"][0]["networks"] = []
    _write(tmp_path, payload)
    assert _view(tmp_path)["participation"] == [
        {"worker": "worker1", "matching_service": "unavailable", "successful_rows": 1}
    ]


def test_missing_and_malformed_collector_snapshots_keep_configuration(
    tmp_path: Path,
) -> None:
    missing = _view(tmp_path)
    assert missing["status"] == "unavailable"
    services = cast("list[dict[str, object]]", missing["services"])
    assert services[0] == {"role": "db1", "status": "unavailable", "container": None}
    (tmp_path / "snapshot.json").write_text('{"services":', encoding="ascii")
    assert _view(tmp_path)["status"] == "conflicting"


def test_unreadable_collector_is_unavailable(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def refuse(_root: Path) -> None:
        raise PermissionError("Snapshot inaccessible")

    monkeypatch.setattr(topology, "_read_snapshot", refuse)
    assert _view(tmp_path)["status"] == "unavailable"
