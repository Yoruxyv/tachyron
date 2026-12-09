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
from uuid import UUID

import pytest
from fastapi.testclient import TestClient

from tachyron import api
from tachyron.distributed import retention, retention_store
from tachyron.distributed.contracts import RetentionError
from tachyron.distributed.observations import Observations
from tachyron.distributed.retention_store import (
    RETENTION_AGE,
    Binding,
    Store,
    _connect,
    _seed,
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


def test_history_write_failure_rolls_back_eviction(store: Store) -> None:
    store.append({"a": 1})
    store.append({"a": 2})

    def authorizer(action: int, table: str | None, *_args: str | None) -> int:
        if action == sqlite3.SQLITE_UPDATE and table == "watermark":
            return sqlite3.SQLITE_DENY
        return sqlite3.SQLITE_OK

    store.db.set_authorizer(authorizer)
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
