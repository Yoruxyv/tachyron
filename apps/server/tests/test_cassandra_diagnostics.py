# Copyright (c) 2026 Hans Valerie
"""Check bounded Cassandra capture projection and offline evidence invariants."""

import json
from copy import deepcopy
from hashlib import sha256
from pathlib import Path
from time import time
from typing import cast

import pytest
from fastapi.encoders import jsonable_encoder

from scripts.verify_cassandra_evidence import (
    check_capture,
    fingerprint,
    verify_cassandra,
)
from tachyron.distributed.cassandra_diagnostics import cassandra_view

_WORKLOAD = "a" * 32
_DEPLOYMENT = "b" * 32
_SCOPE = "c" * 32
_HOSTS = [str(number) * 32 for number in range(1, 5)]
_PARTITIONER = "org.apache.cassandra.dht.Murmur3Partitioner"
_RF3 = {
    "class": "org.apache.cassandra.locator.NetworkTopologyStrategy",
    "datacenter1": "3",
}


def _capture(now: float) -> dict[str, object]:
    members: list[dict[str, object]] = [
        {
            "host_id": host,
            "service": f"db{index}",
            "endpoint": f"10.1.0.{index}",
            "dc": "datacenter1",
            "rack": "rack1",
            "schema_version": "0" * 32,
            "status": "UN",
            "tokens": [str(index * 10)],
        }
        for index, host in enumerate(_HOSTS, 1)
    ]
    ring = fingerprint(_PARTITIONER, _RF3, members)
    return {
        "version": 1,
        "project": "test-project",
        "profile": "stream",
        "deployment_id": _DEPLOYMENT,
        "observer_scope": _SCOPE,
        "started_at": now - 1,
        "captured_at": now,
        "driver_version": "3.30.1",
        "cassandra_version": "5.0.9",
        "partitioner": _PARTITIONER,
        "replication": _RF3,
        "ring_id": ring,
        "post_ring_id": ring,
        "query_host": _HOSTS[0],
        "members": members,
        "requested_partitions": 1,
        "placements": [
            {
                "workload": _WORKLOAD,
                "ordinal": 16,
                "shard": 0,
                "routing_key_hex": "0020" + "61" * 32 + "0000040000000000",
                "token": "21",
                "cql_token": "21",
                "replicas": [_HOSTS[2], _HOSTS[3], _HOSTS[0]],
                "nodetool_replicas": [_HOSTS[0], _HOSTS[2], _HOSTS[3]],
            }
        ],
    }


@pytest.mark.parametrize(
    ("field", "value", "error"),
    [
        ("token", "22", "Cassandra token"),
        ("routing_key_hex", "a" * 84, "typed composite"),
        ("replicas", _HOSTS[:3], "replica placement"),
        ("nodetool_replicas", _HOSTS[:3], "replica placement"),
    ],
)
def test_placement_must_match_all_paths(field: str, value: object, error: str) -> None:
    capture = _capture(100)
    placements = cast("list[dict[str, object]]", capture["placements"])
    placements[0][field] = value
    with pytest.raises(ValueError, match=error):
        check_capture(capture)


def test_fingerprint_refuses_changes_and_recomputes_the_wraparound() -> None:
    capture = _capture(100)
    assert check_capture(capture) == 1
    capture["post_ring_id"] = "f" * 64
    with pytest.raises(ValueError, match="stable ring identity"):
        check_capture(capture)


@pytest.mark.parametrize(
    ("change", "status"),
    [
        ({}, "observed"),
        ({"requested_partitions": 2}, "partial"),
        ({"observer_scope": "f" * 32}, "indeterminate"),
        ({"post_ring_id": "e" * 64}, "indeterminate"),
        ({"version": 2}, "indeterminate"),
    ],
)
def test_projection_respects_scope_and_coverage(
    tmp_path: Path, change: dict[str, object], status: str
) -> None:
    path = tmp_path / "cassandra.json"
    path.write_text(json.dumps({**_capture(time()), **change}), encoding="utf-8")
    data: dict[str, object] = {
        "mode": "stream",
        "clock_scope": _SCOPE,
        "provenance": {"deployment_id": _DEPLOYMENT},
    }
    view = cassandra_view("test-project", _DEPLOYMENT, data, root=tmp_path)
    assert view["status"] == status
    raw: dict[str, object] = {**data, "cassandra": jsonable_encoder(view)}
    reference = None if status == "indeterminate" else path
    verification = verify_cassandra(raw, reference)
    assert verification is not None
    assert verification["placement_rows"] == (0 if reference is None else 1)


def test_missing_and_expired_captures_remain_distinct(tmp_path: Path) -> None:
    data: dict[str, object] = {"mode": "stream", "clock_scope": _SCOPE}
    assert (
        cassandra_view("test-project", _DEPLOYMENT, data, root=tmp_path)["status"]
        == "unavailable"
    )
    (tmp_path / "cassandra.json").write_text(
        json.dumps(_capture(time() - 65)), encoding="utf-8"
    )
    assert (
        cassandra_view("test-project", _DEPLOYMENT, data, root=tmp_path)["status"]
        == "stale"
    )


def _historical_view(tmp_path: Path) -> dict[str, object]:
    data: dict[str, object] = {
        "mode": "stream",
        "clock_scope": _SCOPE,
        "provenance": {"deployment_id": _DEPLOYMENT},
    }
    view = cassandra_view("test-project", _DEPLOYMENT, data, root=tmp_path)
    trial: dict[str, object] = {
        "phase": "majority",
        "outcome": "applied",
        "workload": _WORKLOAD,
        "shard": 0,
        "replicas": _HOSTS[:3],
        "reachable": _HOSTS[:2],
        "row_digest": "a" * 64,
    }
    view["history"] = [
        {
            "name": "captured-quorum",
            "captured_at": 100,
            "ring_id": "a" * 64,
            "placement_artifact": "observations.json",
            "artifacts": {"observations.json": "b" * 64},
            "trials": [
                trial,
                {
                    **trial,
                    "phase": "healed",
                    "reachable": _HOSTS[:3],
                    "outcome": "serial_match",
                },
            ],
        }
    ]
    return {**data, "cassandra": view}


def test_quorum_claims_need_matching_replicas_and_healed_digest(tmp_path: Path) -> None:
    data = _historical_view(tmp_path)
    result = verify_cassandra(data, None)
    assert result is not None
    assert result["historical_trials_checked"] == 2
    assert result["historical_observations"] == "operator_artifacts_required"
    bad = deepcopy(data)
    view = cast("dict[str, object]", bad["cassandra"])
    history = cast("list[dict[str, object]]", view["history"])
    trials = cast("list[dict[str, object]]", history[0]["trials"])
    trials[1]["row_digest"] = "c" * 64
    with pytest.raises(ValueError, match="healed digest correlation"):
        verify_cassandra(bad, None)
    trials[1]["row_digest"] = trials[0]["row_digest"]
    trials[0]["reachable"] = _HOSTS[:1]
    with pytest.raises(ValueError, match="unsupported majority progress"):
        verify_cassandra(bad, None)


def test_history_rejects_an_archive_from_another_ring(tmp_path: Path) -> None:
    capture = _capture(100)
    payload = json.dumps(capture).encode()
    (tmp_path / "observations.json").write_bytes(payload)
    data = _historical_view(tmp_path)
    view = cast("dict[str, object]", data["cassandra"])
    history = cast("list[dict[str, object]]", view["history"])
    history[0]["artifacts"] = {"observations.json": sha256(payload).hexdigest()}
    with pytest.raises(ValueError, match="historical ring identity"):
        verify_cassandra(data, None, tmp_path)
