# Copyright (c) 2026 Hans Valerie
"""Check the offline join against independently assembled captures and rows."""

import json
from hashlib import sha256
from pathlib import Path
from typing import cast

import pytest

from scripts.verify_topology_evidence import verify_topology


@pytest.fixture
def captured(tmp_path: Path) -> tuple[dict[str, object], Path]:
    boot, container, incarnation = "b" * 36, "d" * 64, "c" * 32
    db: dict[str, object] = {
        "container_id": container,
        "started_at": "2026-12-06T00:00:00Z",
        "state": "running",
        "health": "healthy",
        "networks": ["storage"],
        "cpu_limit_cores": 1.0,
        "memory_limit_bytes": 256,
        "change": None,
    }
    worker: dict[str, object] = {
        **db,
        "container_id": "e" * 64,
        "networks": ["workers"],
    }
    scope: dict[str, object] = {
        "version": 1,
        "project": "fixture",
        "observer_scope": "a" * 32,
        "deployment_id": "f" * 32,
        "captured_at": 100.0,
    }
    snapshot: dict[str, object] = {
        **scope,
        "profile": "batch",
        "services": {
            "db1": [{**db, "lifetime": {"boot": boot, "start_ticks": 51}}],
            "worker1": [{**worker, "worker_incarnation": incarnation}],
        },
    }
    payload = json.dumps(snapshot, separators=(",", ":")).encode()
    path = tmp_path / "snapshot.json"
    path.write_bytes(payload)
    reading: dict[str, object] = {
        "node": "db1",
        "status": "observed",
        "source": "container_cgroup_v2",
        "age_seconds": 2.0,
        "cpu_core_percent": None,
        "memory_bytes": 32,
        "memory_limit_bytes": 256,
        "cpu_limit_cores": 1.0,
    }
    current: dict[str, object] = {
        "boot": boot,
        "container": container[:12],
        "start_ticks": 51,
        "memory_bytes": 32,
        "memory_limit_bytes": 256,
        "quota_us": 100_000,
        "period_us": 100_000,
    }
    return {
        "mode": "batch",
        "state": "running",
        "ledger_status": "observed",
        "ledger_age_seconds": 1.0,
        "clock_scope": scope["observer_scope"],
        "provenance": {"deployment_id": scope["deployment_id"]},
        "workers": [
            {
                "identity": "worker1",
                "incarnation": incarnation,
                "last_contact_age_seconds": 2.0,
            }
        ],
        "rows": [
            {"worker": "worker1", "state": name}
            for name in ("succeeded", "failed", "succeeded")
        ],
        "node_resources": [{**reading, "current": current, "previous": None}],
        "topology": {
            **scope,
            "source": "docker_inspect",
            "status": "observed",
            "evaluated_at": 102.0,
            "snapshot_sha256": sha256(payload).hexdigest(),
            "services": [
                {"role": "db1", "status": "observed", "container": db},
                {"role": "worker1", "status": "observed", "container": worker},
                *(
                    {"role": role, "status": "missing", "container": None}
                    for role in ("coordinator", "worker2", "dashboard")
                ),
            ],
            "participation": [
                {
                    "worker": "worker1",
                    "matching_service": "matched",
                    "successful_rows": 2,
                }
            ],
            "resources": [reading],
        },
    }, path


def _view(data: dict[str, object]) -> dict[str, object]:
    return cast("dict[str, object]", data["topology"])


def _first(data: dict[str, object], field: str) -> dict[str, object]:
    return cast("list[dict[str, object]]", data[field])[0]


def test_reference_and_missing_reference_have_distinct_results(
    captured: tuple[dict[str, object], Path],
) -> None:
    data, path = captured
    checked = verify_topology(data, path)
    assert checked is not None
    assert checked == {
        "scope_and_counts": "checked",
        "freshness": "checked",
        "operator_snapshot": "consistent",
        "snapshot_digest": "matched",
    }
    assert verify_topology(data, None) == {
        **checked,
        "operator_snapshot": "reference_required",
        "snapshot_digest": "not_checked",
    }
    view = _view(data)
    del view["evaluated_at"], view["snapshot_sha256"]
    assert verify_topology(data, path) == {
        **checked,
        "freshness": "not_recorded",
        "snapshot_digest": "not_recorded",
    }


@pytest.mark.parametrize(
    ("field", "value", "claim"),
    [
        ("observer_scope", "0" * 32, "observer scope"),
        ("deployment_id", None, "deployment scope"),
        ("captured_at", 101.0, "snapshot captured_at"),
        ("evaluated_at", 130.0, "capture freshness"),
        ("project", "different", "snapshot project"),
        ("snapshot_sha256", "0" * 64, "snapshot digest"),
    ],
)
def test_reference_rejects_scope_and_time_contradictions(
    captured: tuple[dict[str, object], Path], field: str, value: object, claim: str
) -> None:
    data, path = captured
    _view(data)[field] = value
    with pytest.raises(ValueError, match=claim):
        verify_topology(data, path)


@pytest.mark.parametrize(
    ("group", "field", "value", "claim"),
    [
        ("participation", "successful_rows", 3, "successful rows"),
        ("participation", "matching_service", "conflicting", "session link"),
        ("services", "container", None, "service db1"),
        ("resources", "memory_bytes", 64, "resource db1 projection"),
    ],
)
def test_reference_rejects_inconsistent_projections(
    captured: tuple[dict[str, object], Path],
    group: str,
    field: str,
    value: object,
    claim: str,
) -> None:
    data, path = captured
    _first(_view(data), group)[field] = value
    with pytest.raises(ValueError, match=claim):
        verify_topology(data, None if field == "successful_rows" else path)


def test_old_container_reading_must_be_withheld(
    captured: tuple[dict[str, object], Path],
) -> None:
    data, path = captured
    current = cast("dict[str, object]", _first(data, "node_resources")["current"])
    current["container"] = "0" * 12
    view = _view(data)
    with pytest.raises(ValueError, match="resource db1 lifetime"):
        verify_topology(data, path)
    view["resources"] = [{"node": "db1", "status": "lifetime mismatch"}]
    result = verify_topology(data, path)
    assert result is not None
    assert result["operator_snapshot"] == "consistent"
    _first(view, "resources")["memory_bytes"] = 32
    with pytest.raises(ValueError, match="withheld resource db1 values"):
        verify_topology(data, path)


def test_reference_is_bounded(captured: tuple[dict[str, object], Path]) -> None:
    data, path = captured
    path.write_bytes(b" " * 32769)
    with pytest.raises(ValueError, match="byte limit"):
        verify_topology(data, path)


def test_stale_capture_keeps_historical_services_and_withholds_links_and_readings(
    captured: tuple[dict[str, object], Path],
) -> None:
    data, path = captured
    view = _view(data)
    view.update(status="stale", evaluated_at=130.0)
    for row in cast("list[dict[str, object]]", view["services"]):
        row["status"] = "stale"
    _first(view, "participation")["matching_service"] = "unavailable"
    view["resources"] = [{"node": "db1", "status": "lifetime unavailable"}]
    assert verify_topology(data, path) == {
        "scope_and_counts": "checked",
        "freshness": "checked",
        "operator_snapshot": "consistent",
        "snapshot_digest": "matched",
    }
