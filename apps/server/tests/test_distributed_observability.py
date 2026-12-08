# Copyright (c) 2026 Hans Valerie
"""Distributed API boundaries, observation provenance, and result integrity."""

import asyncio
import sys
from pathlib import Path
from threading import Lock
from types import SimpleNamespace
from typing import cast
from uuid import UUID

import pytest
from fastapi.testclient import TestClient

from tachyron import api
from tachyron.distributed import observations, resources
from tachyron.distributed.contracts import PublishRequest
from tachyron.distributed.latency import Interval, distributions
from tachyron.distributed.observations import Observations, Result, TaskObservation
from tachyron.distributed.provenance import deployment_identity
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
        response = client.get(_PREFIX + "/summary", headers=_HEADERS)
        assert response.status_code == 404
        assert "X-Tachyron-Deployment-Mode" not in response.headers
        assert client.get(_PREFIX + "/diagnostics", headers=_HEADERS).status_code == 404
        assert client.post(_PREFIX + "/publish", headers=_HEADERS).status_code == 404


@pytest.mark.parametrize("mode", ["batch", "stream"])
def test_quick_start_hint_preserves_operator_and_origin_checks(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, mode: str
) -> None:
    preview = SimpleNamespace(
        config=SimpleNamespace(mode=mode),
        close=lambda: None,
        authorized=lambda _authorization: False,
    )

    def load(_path: Path) -> SimpleNamespace:
        return preview

    monkeypatch.setattr(api, "load_preview", load)
    settings = Settings(data_dir=tmp_path, distributed_config=tmp_path / "config")
    hint = "X-Tachyron-Deployment-Mode"
    with TestClient(api.create_app(settings), base_url="http://localhost") as client:
        summary_url = _PREFIX + "/summary"
        challenge = client.get(summary_url, headers=_HEADERS)
        assert challenge.status_code == 401
        assert challenge.headers[hint] == mode
        assert challenge.headers["cache-control"] == "no-store"
        assert challenge.json() == {"detail": "distributed_operator_required"}

        cross_site = client.get(
            summary_url, headers={**_HEADERS, "Origin": "https://example.org"}
        )
        assert cross_site.status_code == 403
        assert hint not in cross_site.headers

        wrong_token = client.get(
            summary_url, headers={**_HEADERS, "Authorization": "Bearer invalid"}
        )
        assert wrong_token.status_code == 401
        assert hint not in wrong_token.headers

        control = client.post(_PREFIX + "/start", headers=_HEADERS)
        assert control.status_code == 401
        assert hint not in control.headers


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


def test_paused_stream_counts_do_not_wait_for_a_rate_sample(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    obs = Observations("stream", ())
    monkeypatch.setattr(observations, "monotonic", lambda: obs.started + 1)
    obs.ingress(UUID(int=1).hex)
    obs.ingress(UUID(int=2).hex)
    snapshot = obs.summary()
    assert snapshot["stream_counts"] == {
        "deliveries": 0,
        "repeated_logical_ids": 0,
        "first_confirmations": 2,
    }
    assert obs.samples[-1].confirmed_logical_ingress_observed == 1


@pytest.mark.skipif(sys.platform != "linux", reason="Linux durable directory locking")
def test_volume_identity_is_persistent_and_refuses_a_damaged_marker(
    tmp_path: Path,
) -> None:
    created = deployment_identity(tmp_path, "batch")
    assert created is not None
    assert deployment_identity(tmp_path, "batch") == created
    assert deployment_identity(tmp_path, "stream") not in (None, created)
    fresh = tmp_path / "other"
    fresh.mkdir()
    assert deployment_identity(fresh, "batch") not in (None, created)
    marker = tmp_path / ".evidence-batch-v1"
    marker.write_bytes(b"invalid marker")
    assert deployment_identity(tmp_path, "batch") is None
    assert marker.read_bytes() == b"invalid marker"


def test_provenance_distinguishes_missing_stale_and_historical_sources(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    obs = Observations("stream", (), _ID)
    monkeypatch.setattr(observations, "monotonic", lambda: obs.started + 1)
    monkeypatch.setattr(observations, "time", lambda: 1024.0)
    obs.broker_sample({"pending": 12})
    obs.backlog_audit = {"status": "verified", "observed_at_unix_seconds": 1000.0}

    def sources() -> dict[str, observations.Source]:
        return cast("dict[str, observations.Source]", obs.provenance()["sources"])

    assert sources()["ledger"].status == "unavailable"
    assert sources()["broker"].freshness == "fresh"
    assert sources()["broker"].observed_at_unix_seconds == pytest.approx(1024.0)
    assert sources()["logical_backlog"].kind == "historical"
    assert sources()["node_resources"].reason == "service_lifetime_unbound"
    monkeypatch.setattr(observations, "monotonic", lambda: obs.started + 15)
    assert sources()["broker"].freshness == "stale"
    assert sources()["broker"].observed_at_unix_seconds == pytest.approx(1024.0)
    obs.unconfirmed_read()
    assert sources()["ledger"].status == "indeterminate"
    restarted = Observations("stream", (), _ID)
    assert restarted.boot != obs.boot
    assert restarted.deployment_id == obs.deployment_id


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
    current.write_text(
        f"{key} 100 12000000 12 2000000 10 100 150000 100000 abcdef012345"
    )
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
            topology_project=None,
            config=SimpleNamespace(
                mode="batch",
                batch_id=UUID(int=1),
                cassandra=["db1"],
                broker=None,
                prometheus=False,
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
        assert client.get(_PREFIX + "/diagnostics", headers=_HEADERS).status_code == 401
        assert client.get(_PREFIX + "/recovery", headers=_HEADERS).status_code == 401
        assert client.get(_PREFIX + "/stream", headers=_HEADERS).status_code == 401
        assert client.get(_PREFIX + "/performance", headers=_HEADERS).status_code == 401
        bad_origin = {**_HEADERS, "Origin": "https://example.org"}
        assert client.get(_PREFIX + "/evidence", headers=bad_origin).status_code == 403
        assert (
            client.get(_PREFIX + "/diagnostics", headers=bad_origin).status_code == 403
        )
        assert client.get(_PREFIX + "/recovery", headers=bad_origin).status_code == 403
        assert (
            client.get(_PREFIX + "/performance", headers=bad_origin).status_code == 403
        )
        authenticated = {**_HEADERS, "Authorization": _OPERATOR}
        assert client.get(_PREFIX + "/stream", headers=authenticated).status_code == 404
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
        assert summary.json()["deployment_id"] == obs.deployment_id
        assert "matched_performance" not in summary.json()
        performance = client.get(_PREFIX + "/performance", headers=authenticated)
        assert performance.status_code == 200
        assert performance.headers["cache-control"] == "no-store"
        assert performance.json() == {"version": 1, "study": None}
        diagnostics = client.get(_PREFIX + "/diagnostics", headers=authenticated)
        assert diagnostics.status_code == 200
        assert diagnostics.headers["cache-control"] == "no-store"
        assert diagnostics.json()["observer_scope"] == obs.boot
        recovery = client.get(_PREFIX + "/recovery", headers=authenticated)
        assert recovery.status_code == 200
        assert recovery.headers["cache-control"] == "no-store"
        assert recovery.json()["clock_scope"] == obs.boot
        assert recovery.json()["transitions"] == []
        evidence = client.get(_PREFIX + "/evidence", headers=authenticated).json()
        assert evidence["version"] == 1
        assert evidence["provenance"]["observer_scope"] == evidence["clock_scope"]
        assert evidence["provenance"]["sources"] == diagnostics.json()["sources"]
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
