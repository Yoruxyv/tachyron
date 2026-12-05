# Copyright (c) 2026 Hans Valerie
"""Distributed API boundaries, observation provenance, and result integrity."""

import asyncio
from pathlib import Path
from threading import Lock
from types import SimpleNamespace
from typing import cast
from uuid import UUID

import pytest
from fastapi.testclient import TestClient

from tachyron import api
from tachyron.distributed import resources
from tachyron.distributed.contracts import PublishRequest
from tachyron.distributed.latency import Interval, distributions
from tachyron.distributed.observations import Observations, Result, TaskObservation
from tachyron.distributed.resources import node_resources
from tachyron.distributed.runtime import Preview
from tachyron.remote.worker_metrics import WorkerMetrics
from tachyron.settings import Settings

_PREFIX = "/api/distributed/v1"
_HEADERS = {"X-Tachyron-Request": "1"}
_OPERATOR = "Bearer " + "synthetic-test-credential-" * 2
_ID = UUID(int=1).hex


def test_disabled_routes_leave_standalone_healthy(tmp_path: Path) -> None:
    with TestClient(
        api.create_app(Settings(data_dir=tmp_path)), base_url="http://localhost"
    ) as client:
        assert client.get("/health").json() == {"status": "ok"}
        assert client.get(_PREFIX + "/summary", headers=_HEADERS).status_code == 404
        assert client.post(_PREFIX + "/publish", headers=_HEADERS).status_code == 404


def test_observations_keep_broker_and_terminal_authority_separate() -> None:
    obs = Observations("stream", ("worker1",))
    obs.broker_sample({"pending": 12, "ack_floor": 99})
    obs.delivery(_ID)
    obs.delivery(_ID)
    data = obs.summary(evidence=True)
    assert data["states"] is None
    assert data["attempts"] is None
    assert data["ledger_coverage"] == "partial"
    assert data["ledger_status"] == "unavailable"
    assert obs.deliveries == 2
    assert obs.replays == 1


def test_rpc_counters_keep_method_and_transport_result() -> None:
    metrics = WorkerMetrics()
    metrics.rpc("register", succeeded=True, elapsed_us=123)
    metrics.rpc("pull", succeeded=False, elapsed_us=456)
    snapshot = metrics.fields()
    assert snapshot["rpc_samples"] == 2
    assert snapshot["rpc_elapsed_us"] == 579
    assert snapshot["rpc_register_ok_count"] == 1
    assert snapshot["rpc_pull_error_elapsed_us"] == 456
    assert "rpc_pull_ok_count" not in snapshot


def test_latency_exports_count_censoring_and_apply_sample_thresholds() -> None:
    kind = "api_offer_to_confirmed_terminal"
    same = [Interval(kind, "current", 0, value) for value in range(1, 21)]
    missing = Interval(kind, "current", 100, None, "terminal_not_observed")
    stale = Interval(kind, "previous", 0, 1000)
    result = distributions([*same, missing, stale], "current")[kind]
    assert result == {
        "unit": "seconds",
        "observations": 21,
        "samples": 20,
        "censored": 1,
        "p50": 10,
        "p95": 19,
        "p99": None,
    }


def test_interrupted_offer_counts_as_censored_and_releases_slot() -> None:
    async def unavailable(*_args: object) -> dict[str, object]:
        raise OSError("Outbox unavailable")

    obs = Observations("stream", ())
    slot = Lock()
    preview = cast(
        "Preview",
        SimpleNamespace(
            config=SimpleNamespace(broker=SimpleNamespace(inputs={})),
            closed=False,
            obs=obs,
            publish_slot=slot,
            _offer=unavailable,
        ),
    )
    result = asyncio.run(Preview.offer(preview, PublishRequest(event_id=UUID(int=1))))
    assert result["status"] == "indeterminate"
    assert not slot.locked()
    latency = distributions(obs.intervals, obs.boot)["api_offer_to_puback"]
    assert latency["censored"] == 1
    assert latency["samples"] == 0


def test_node_cpu_rate_refuses_reset_and_reports_full_cgroup_memory(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    node = tmp_path / "db1"
    node.mkdir()
    key = "a" * 36
    (node / "previous").write_text(f"{key} 100 10000000 10 1000000 8 max max 100000")
    current = node / "current"
    current.write_text(f"{key} 100 12000000 12 2000000 10 100 150000 100000")
    monkeypatch.setattr(resources, "time", lambda: 13)
    (row,) = node_resources(("db1",), root=tmp_path)
    assert row["cpu_core_percent"] == 50
    assert row["memory_bytes"] == 10
    assert row["cpu_limit_cores"] == pytest.approx(1.5)
    current.write_text(f"{key} 101 12000000 12 2000000 10 100 150000 100000")
    (row,) = node_resources(("db1",), root=tmp_path)
    assert row["cpu_core_percent"] is None


def test_http_checks_identity_integrity_and_local_origin(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    obs = Observations("batch", ("worker1",))
    obs.rows[(_ID, 0)] = TaskObservation(
        _ID, 0, 3, 1, "succeeded", "worker1", None, None
    )
    path = tmp_path / "result.png"
    path.write_bytes(b"bad bytes")
    obs.results[(_ID, 0)] = Result(path, 9, "0" * 64)

    def authorized(authorization: str) -> bool:
        return authorization == _OPERATOR

    preview = cast(
        "Preview",
        SimpleNamespace(
            obs=obs,
            config=SimpleNamespace(
                batch_id=UUID(int=1), cassandra=["db1"], broker=None, prometheus=False
            ),
            close=lambda: None,
            authorized=authorized,
        ),
    )

    def load(_path: Path) -> Preview:
        return preview

    monkeypatch.setattr(api, "load_preview", load)
    settings = Settings(data_dir=tmp_path / "standalone", distributed_config=path)
    with TestClient(api.create_app(settings), base_url="http://localhost") as client:
        assert client.get(_PREFIX + "/summary").status_code == 403
        assert client.get(_PREFIX + "/summary", headers=_HEADERS).status_code == 401
        bad_origin = {**_HEADERS, "Origin": "https://example.org"}
        assert client.get(_PREFIX + "/evidence", headers=bad_origin).status_code == 403
        authenticated = {**_HEADERS, "Authorization": _OPERATOR}
        assert (
            client.post(
                _PREFIX + "/start",
                headers={**_HEADERS, "Authorization": "Bearer wrong"},
            ).status_code
            == 401
        )
        assert (
            client.get(
                _PREFIX + "/summary",
                headers=[
                    *_HEADERS.items(),
                    ("Authorization", _OPERATOR),
                    ("Authorization", _OPERATOR),
                ],
            ).status_code
            == 401
        )
        summary = client.get(_PREFIX + "/summary", headers=authenticated)
        assert summary.status_code == 200
        assert summary.headers["cache-control"] == "no-store"
        assert summary.json()["states"] == {"succeeded": 1}
        assert (
            client.get(_PREFIX + f"/results/{_ID}/0", headers=authenticated).status_code
            == 503
        )
        assert (
            client.get(_PREFIX + f"/results/{_ID}/1", headers=authenticated).status_code
            == 404
        )
        assert (
            client.get(_PREFIX + "/metrics", headers=authenticated).status_code == 404
        )
        assert (
            client.post(
                _PREFIX + "/publish", headers=authenticated, content=b"x" * 2049
            ).status_code
            == 413
        )
