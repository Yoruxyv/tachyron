# Copyright (c) 2026 Hans Valerie
"""Verify bounded retention without requiring a real quota in the unit suite."""

import json
import sqlite3
import sys
from collections.abc import Generator
from concurrent.futures import Future
from contextlib import closing
from multiprocessing import get_context
from multiprocessing.synchronize import Event as ProcessEvent
from pathlib import Path
from threading import Event, Thread
from types import SimpleNamespace
from unittest.mock import patch
from uuid import UUID

import pytest
from fastapi.testclient import TestClient

from tachyron import api
from tachyron.distributed import observations, retention, retention_store, runtime
from tachyron.distributed.contracts import RetentionError
from tachyron.distributed.observations import (
    STALE_SECONDS,
    Observations,
    WorkerObservation,
)
from tachyron.distributed.retention_store import (
    RETENTION_AGE,
    Binding,
    Store,
    _connect,
    _seed,
    _verify_protected_paths,
    mount_budget,
    open_store,
)
from tachyron.settings import Settings

_ID = "1" * 32
_OTHER = "2" * 32
_BUDGET = 2**20
_HEADERS = {"X-Tachyron-Request": "1", "Authorization": "Bearer fake-operator"}


@pytest.fixture
def store(tmp_path: Path) -> Generator[Store]:
    path = tmp_path / "history.db"
    binding: Binding = json.loads(_seed(path, _ID, "stream", _BUDGET))
    with closing(_connect(path, _BUDGET)) as db:
        yield Store(db, binding, 384)


def test_eviction_commits_with_publication(store: Store) -> None:
    for index in range(4):
        store.append({"n": index}, scope="boot-a")
    assert store.mark.sequence == 4
    assert store.mark.pruned_through == store.mark.size_removed == 2
    assert store.page(0, 1, None)["records"] == [
        {"sequence": 3, "observation": {"n": 2}}
    ]
    assert store.page(0, 1, None)["has_more"] is True
    assert store.page(3, 1, None)["has_more"] is False
    with pytest.raises(RetentionError, match="foreign_store"):
        store.page(0, 1, _OTHER)


def _deny_watermark_update(action: int, table: str | None, *_args: str | None) -> int:
    if action == sqlite3.SQLITE_UPDATE and table == "watermark":
        return sqlite3.SQLITE_DENY
    return sqlite3.SQLITE_OK


def test_history_write_failure_rolls_back_eviction(store: Store) -> None:
    store.append({"a": 1})
    store.append({"a": 2})
    store.db.set_authorizer(_deny_watermark_update)
    with pytest.raises(sqlite3.DatabaseError):
        store.append({"a": 3})
    store.db.set_authorizer(None)
    assert store.mark.sequence == 2
    assert store.mark.size_removed == 0
    assert [seq for (seq,) in store.db.execute("SELECT sequence FROM records")] == [
        1,
        2,
    ]


def test_expiry_without_ingress_and_backwards_wall_clock(
    store: Store, monkeypatch: pytest.MonkeyPatch
) -> None:
    store.append({"value": "first"})
    wall = store.anchor
    duration = store.anchor_mono
    monkeypatch.setattr(retention_store, "time", lambda: wall - RETENTION_AGE)
    monkeypatch.setattr(
        retention_store, "monotonic", lambda: duration + RETENTION_AGE + 1
    )
    assert store.page(0, 1, None)["records"] == []
    store.expire()
    assert store.mark.pruned_through == store.mark.age_removed == 1
    assert store.db.execute("SELECT count(*) FROM records").fetchone() == (0,)
    store.append({"value": "later"})
    assert store.mark.sequence == 2
    assert store.page(0, 1, None)["records"] == [
        {"sequence": 2, "observation": {"value": "later"}}
    ]


def test_expiry_clock_advances_after_forward_correction(
    store: Store, monkeypatch: pytest.MonkeyPatch
) -> None:
    wall = store.anchor + RETENTION_AGE * 2
    tick = store.anchor_mono
    monkeypatch.setattr(retention_store, "time", lambda: wall)
    monkeypatch.setattr(retention_store, "monotonic", lambda: tick)
    store.append({"after_wall_correction": True})
    tick += RETENTION_AGE + 1
    wall -= RETENTION_AGE * 2
    store.expire()
    assert store.mark.age_removed == 1


def _hold_uncommitted(path: Path, ready: ProcessEvent) -> None:
    with closing(sqlite3.connect(path)) as db:
        db.execute("DELETE FROM records")
        db.execute("DELETE FROM watermark")
        ready.set()
        Event().wait(20)


def test_interrupted_transaction_keeps_committed_prefix(
    store: Store, tmp_path: Path
) -> None:
    store.append({"committed": True}, scope="prior")
    path = tmp_path / "history.db"
    context = get_context("spawn")
    ready = context.Event()
    child = context.Process(target=_hold_uncommitted, args=(path, ready))
    child.start()
    try:
        assert ready.wait(5)
        assert path.with_suffix(".db-journal").is_file()
    finally:
        child.kill()
        child.join(5)
        assert not child.is_alive()
        child.close()
    with closing(_connect(path, _BUDGET)) as db:
        recovered = Store(db, store.binding, 384)
        assert recovered.mark.scope == "prior"
        assert not recovered.mark.clean
        assert recovered.page(0, 1, None)["records"] == [
            {"sequence": 1, "observation": {"committed": True}}
        ]


def _read_expired_before_pruning(
    path: Path, binding: Binding, cutoff_clock: float, ready: ProcessEvent
) -> None:
    with (
        patch.object(retention_store, "time", return_value=cutoff_clock),
        closing(_connect(path, _BUDGET)) as db,
    ):
        store = Store(db, binding, 384)
        assert store.page(0, 1, None)["records"] == []
        assert db.execute("SELECT count(*) FROM records").fetchone() == (1,)
        assert store.mark.pruned_through == 0
        ready.set()
        Event().wait(20)


def test_history_cutoff_survives_interruption_before_pruning(
    store: Store, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    store.append({"formerly_visible": True})
    assert store.page(0, 1, None)["records"]
    path = tmp_path / "history.db"
    prior_clock = store.mark.age_clock
    forward_clock = prior_clock + RETENTION_AGE + 1
    context = get_context("spawn")
    ready = context.Event()
    child = context.Process(
        target=_read_expired_before_pruning,
        args=(path, store.binding, forward_clock, ready),
    )
    child.start()
    try:
        assert ready.wait(10)
    finally:
        child.kill()
        child.join(5)
        assert not child.is_alive()
        child.close()

    monkeypatch.setattr(retention_store, "time", lambda: prior_clock - 100)
    with closing(_connect(path, _BUDGET)) as db:
        restarted = Store(db, store.binding, 384)
        assert restarted.mark.age_clock >= forward_clock
        assert restarted.mark.age_removed == 0
        assert db.execute("SELECT count(*) FROM records").fetchone() == (1,)
        db.set_authorizer(_deny_watermark_update)
        assert restarted.page(0, 1, None)["records"] == []
        db.set_authorizer(None)
        restarted.expire()
        assert restarted.mark.age_removed == restarted.mark.pruned_through == 1
        assert db.execute("SELECT count(*) FROM records").fetchone() == (0,)


def test_history_cutoff_requires_commit(
    store: Store, monkeypatch: pytest.MonkeyPatch
) -> None:
    store.append({"before_correction": True})
    saved = store.mark
    monkeypatch.setattr(
        retention_store, "time", lambda: saved.age_clock + RETENTION_AGE + 1
    )
    store.db.set_authorizer(_deny_watermark_update)
    with pytest.raises(sqlite3.DatabaseError):
        store.page(0, 1, None)
    store.db.set_authorizer(None)
    assert store.mark == saved
    assert store.db.execute("SELECT count(*) FROM records").fetchone() == (1,)
    assert store.page(0, 1, None)["records"] == []


def test_protected_paths_must_be_disjoint_across_mount_boundaries(
    tmp_path: Path,
) -> None:
    root = tmp_path / "retention"
    root.mkdir()
    nested = root / "credentials"
    nested.touch()
    sibling = tmp_path / "workload"
    sibling.mkdir()
    # Simulate a separate ext4 device to isolate the containment checks.
    other_device = tmp_path.stat().st_dev + 1
    _verify_protected_paths(root, other_device, (sibling,))
    for protected in (nested, root, tmp_path):
        with pytest.raises(RetentionError, match="storage_not_independently_capped"):
            _verify_protected_paths(root, other_device, (protected,))
    with pytest.raises(RetentionError, match="storage_not_independently_capped"):
        _verify_protected_paths(root, sibling.stat().st_dev, (sibling,))


@pytest.mark.skipif(sys.platform != "linux", reason="Linux retention mount aliases")
def test_protected_paths_check_symlink_locations_and_targets(tmp_path: Path) -> None:
    root = tmp_path / "history"
    root.mkdir()
    nested = root / "nested"
    nested.touch()
    outside = tmp_path / "outside"
    outside.touch()
    alias_inside = root / "credential"
    alias_inside.symlink_to(outside)
    alias_outside = tmp_path / "alias"
    alias_outside.symlink_to(nested)
    other_device = tmp_path.stat().st_dev + 1
    for protected in (alias_inside, alias_outside):
        with pytest.raises(RetentionError, match="storage_not_independently_capped"):
            _verify_protected_paths(root, other_device, (protected,))


def test_stream_retention_protects_both_credentials_and_every_configured_input(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    config = runtime.PreviewConfig(
        mode="stream",
        state=tmp_path / "state",
        cassandra=["db1"],
        tls=tmp_path / "tls",
        operator_token_file=tmp_path / "token",
        broker=runtime.BrokerConfig(
            consumer_password=tmp_path / "consumer",
            producer="producer",
            producer_password=tmp_path / "producer",
            outbox=tmp_path / "outbox",
            inputs={"first": tmp_path / "input1", "second": tmp_path / "input2"},
        ),
    )
    preview = runtime.Preview.__new__(runtime.Preview)
    preview.config = config
    preview.obs = Observations("stream", (), _ID)
    captured: list[Path] = []

    def collect_paths(
        _root: Path, _state: Path, _obs: Observations, protected: tuple[Path, ...]
    ) -> None:
        captured.extend(protected)

    monkeypatch.setattr(runtime, "Retention", collect_paths)
    preview.enable_retention(tmp_path / "history", (tmp_path / "api",))
    assert set(captured) == {
        tmp_path / name
        for name in (
            "api",
            "state",
            "tls",
            "token",
            "outbox",
            "consumer",
            "producer",
            "input1",
            "input2",
        )
    }


def test_missing_mount_cannot_use_a_shared_ordinary_directory(tmp_path: Path) -> None:
    with pytest.raises(RetentionError, match="storage_not_independently_capped"):
        mount_budget(tmp_path, ())


@pytest.mark.skipif(sys.platform != "linux", reason="Linux private directory lock")
def test_reopen_rejects_foreign_binding_before_sqlite_access(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def measured_budget(_root: Path, _protected: tuple[Path, ...]) -> int:
        return _BUDGET

    monkeypatch.setattr(retention_store, "mount_budget", measured_budget)
    with open_store(tmp_path, _ID, "stream", ()) as local:
        local.append({"value": "mine"}, scope="first")
        with (
            pytest.raises(RetentionError, match="store_busy"),
            open_store(tmp_path, _ID, "stream", ()),
        ):
            pytest.fail("Second writer acquired the mount")
    database = tmp_path / "history/history.db"
    original = database.read_bytes()
    with (
        pytest.raises(RetentionError, match="foreign_store"),
        open_store(tmp_path, _OTHER, "stream", ()),
    ):
        pytest.fail("Foreign deployment opened the database")
    assert database.read_bytes() == original


def test_observation_snapshot_is_best_effort() -> None:
    obs = Observations("stream", ())
    entered = Event()
    release = Event()

    def hold_live_lock() -> None:
        with obs.lock:
            entered.set()
            release.wait()

    thread = Thread(target=hold_live_lock)
    thread.start()
    try:
        assert entered.wait(2)
        assert obs.retention_sample() is None
    finally:
        release.set()
        thread.join()
    sample = obs.retention_sample()
    assert sample is not None
    assert sample["type"] == "sample"
    assert sample["clock_scope"] == obs.boot
    assert sample["ledger"] == {
        "status": "unavailable",
        "coverage": "partial",
        "counter_sample_utc": None,
        "observed_successes": None,
        "observed_terminal": None,
    }


@pytest.mark.parametrize(
    ("snapshot_age", "last_contact_age", "unconfirmed", "expected"),
    [
        (1.0, 2.0, False, "observed"),
        (1.0, STALE_SECONDS - 1.0, False, "stale"),
        (float(STALE_SECONDS), 0.0, False, "stale"),
        (1.0, 2.0, True, "indeterminate"),
    ],
)
def test_retained_worker_status_uses_capture_time(
    snapshot_age: float,
    last_contact_age: float,
    unconfirmed: bool,
    expected: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(observations, "monotonic", lambda: 100 + snapshot_age)
    obs = Observations("stream", ())
    obs.sampled = 100.0 + snapshot_age
    obs.sampled_at = 500.0 + snapshot_age
    obs.workers_sampled = (100.0, 500.0)
    obs.read_unconfirmed = unconfirmed
    obs.workers = (
        WorkerObservation(
            identity="worker",
            incarnation="session",
            capacity=1,
            last_contact_age_seconds=last_contact_age,
            busy=True,
            status="observed",
            rss_bytes=None,
            cpu_core_percent=None,
            interval_seconds=None,
            execution_samples=None,
            rpc_samples=None,
            rpc_elapsed_seconds=None,
            transfer_bytes=None,
            transfer_elapsed_seconds=None,
        ),
    )

    sample = obs.retention_sample()
    assert sample is not None
    source_status = (
        expected if unconfirmed or snapshot_age >= STALE_SECONDS else "observed"
    )
    if not unconfirmed:
        assert sample["ledger"] == {
            "status": "observed",
            "coverage": "partial",
            "counter_sample_utc": None,
            "observed_successes": None,
            "observed_terminal": None,
        }
    assert sample["workers"] == {
        "status": source_status,
        "source_utc": 500.0,
        "sessions": [
            {
                "identity": "worker",
                "status": expected,
                "busy": True if expected == "observed" else None,
            }
        ],
    }


def test_unknown_identity_never_opens_storage(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def refuse_open(*_args: object) -> None:
        pytest.fail("Unverified identity tried to open a store")

    monkeypatch.setattr(retention, "open_store", refuse_open)
    worker = retention.Retention(tmp_path, tmp_path, Observations("batch", ()), ())
    worker.close()
    with pytest.raises(RetentionError, match="deployment_identity_unavailable"):
        worker.read(0, 1, None)
    assert not list(tmp_path.iterdir())


def test_restart_marks_the_prior_scope_tail_unknown(
    store: Store, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def idle(_worker: retention.Retention) -> None:
        pass

    monkeypatch.setattr(retention.Retention, "_run", idle)
    store.row_budget = 4096
    store.append({"type": "sample", "clock_scope": "prior"}, scope="prior")
    (tmp_path / ".evidence-stream-v1").write_bytes((_ID + "\n").encode("ascii"))
    observer = Observations("stream", (), _ID)
    worker = retention.Retention(tmp_path, tmp_path, observer, ())
    worker.close()
    worker._serve(store)
    record = store.db.execute(
        "SELECT record FROM records WHERE sequence = 2"
    ).fetchone()
    started = json.loads(record[0])
    assert started["type"] == "scope_started"
    assert started["clock_scope"] == observer.boot
    assert started["previous_scope"] == "prior"
    assert started["previous_sequence"] == 1
    assert started["previous_tail"] == "unknown"
    assert store.mark.clean


def test_export_queue_refuses_the_fifth_waiter(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    entered = Event()
    release = Event()

    def hold_worker(_self: retention.Retention) -> None:
        entered.set()
        release.wait()

    monkeypatch.setattr(retention.Retention, "_run", hold_worker)
    worker = retention.Retention(tmp_path, tmp_path, Observations("batch", ()), ())
    try:
        assert entered.wait(2)
        worker._reason = None
        for _ in range(4):
            worker._reads.put_nowait(retention._Read(0, 1, None, Future()))
        with pytest.raises(RetentionError, match="retention_busy"):
            worker.read(0, 1, None)
    finally:
        release.set()
        worker.close()


@pytest.mark.parametrize("enabled", [False, True])
def test_history_keeps_local_operator_boundary_and_v1_evidence(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, enabled: bool
) -> None:
    def page(_after: int, limit: int, _store_id: str | None) -> dict[str, object]:
        return {"kind": "historical", "version": 1, "limit": limit}

    preview = SimpleNamespace(
        authorized=lambda auth: auth == _HEADERS["Authorization"],
        obs=Observations("batch", (), _ID),
        topology_project=None,
        config=SimpleNamespace(
            mode="batch",
            batch_id=UUID(hex=_ID),
            broker=None,
            cassandra=[],
            prometheus=False,
        ),
        retention=SimpleNamespace(read=page) if enabled else None,
        close=lambda: None,
    )

    def load(_config: Path) -> SimpleNamespace:
        return preview

    monkeypatch.setattr(api, "load_preview", load)
    settings = Settings(
        data_dir=tmp_path / "data", distributed_config=tmp_path / "conf"
    )
    url = "/api/distributed/v1"
    with TestClient(api.create_app(settings), base_url="http://localhost") as client:
        assert (
            client.get(
                f"{url}/history", headers={"X-Tachyron-Request": "1"}
            ).status_code
            == 401
        )
        assert (
            client.get(
                f"{url}/history", headers={**_HEADERS, "Origin": "https://example.org"}
            ).status_code
            == 403
        )
        assert (
            client.get(f"{url}/history?limit=33", headers=_HEADERS).status_code == 422
        )
        response = client.get(f"{url}/history?limit=1", headers=_HEADERS)
        assert response.status_code == (200 if enabled else 404)
        assert response.headers["cache-control"] == "no-store"
        if enabled:
            assert response.json() == {"kind": "historical", "version": 1, "limit": 1}
        for route in ("summary", "evidence"):
            current = client.get(f"{url}/{route}", headers=_HEADERS)
            assert current.status_code == 200
            assert current.json()["version"] == 1
            assert "history" not in current.json()
