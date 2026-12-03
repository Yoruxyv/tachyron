# Copyright (c) 2026 Hans Valerie
"""Import ownership at startup, cancellation, shutdown, and publication boundaries."""

import asyncio
import sqlite3
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Barrier, Event
from typing import cast
from uuid import UUID, uuid4

import pytest
from fastapi import Response
from fastapi.testclient import TestClient
from starlette.types import Message, Scope

from tachyron.api import create_app
from tachyron.imports.models import DatasetImportError, Operation
from tachyron.imports.routes import cancel as cancel_route
from tachyron.imports.routes import owned_thread
from tachyron.imports.service import Session
from tachyron.imports.storage import Catalog
from tachyron.jobs.coordinator import AdmissionError, Coordinator
from tachyron.jobs.models import RunRequest
from tests.test_dataset_imports import payload, png, settings


def test_cancel_between_receipt_commit_and_session_attachment(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Check cancel between receipt commit and session attachment.

    Args:
        tmp_path: Pytest-managed temporary workspace for the case.
        monkeypatch: Scoped fixture that restores changes after the test.
    """
    created, attach, started, proceed, cancelling = (
        Event(),
        Event(),
        Event(),
        Event(),
        Event(),
    )
    initialize, start = Session.__init__, Session.start

    def before_attach(
        session: Session, catalog: Catalog, identifier: str, digest: str, boundary: str
    ) -> None:
        """Provide before attach behavior for the test.

        Args:
            session: Owned import helper session for the operation.
            catalog: Managed dataset catalog that owns the import records.
            identifier: Identifier supplied by the current test fixture.
            digest: Expected SHA-256 digest for the bytes or metadata under validation.
            boundary: Multipart framing boundary for the admitted upload.
        """
        initialize(session, catalog, identifier, digest, boundary)
        created.set()
        assert attach.wait(10)

    def before_start(session: Session) -> None:
        """Provide before start behavior for the test.

        Args:
            session: Owned import helper session for the operation.
        """
        started.set()
        assert proceed.wait(10)
        start(session)

    monkeypatch.setattr(Session, "__init__", before_attach)
    monkeypatch.setattr(Session, "start", before_start)
    body, headers, identifier = payload({"a.png": png()})
    with (
        TestClient(
            create_app(settings(tmp_path)), base_url="http://127.0.0.1"
        ) as client,
        ThreadPoolExecutor(max_workers=2) as executor,
    ):
        manager = cast("Coordinator", client.app_state["coordinator"])
        request = executor.submit(
            client.post, "/api/dataset-imports", content=body, headers=headers
        )

        def cancel() -> Operation:
            """Coordinate the cancel step in the test.

            Returns:
                Import state and the evidence retained for that operation.
            """
            cancelling.set()
            return cancel_route(UUID(identifier), manager, Response())

        try:
            assert created.wait(10)
            cancellation = executor.submit(cancel)
            assert cancelling.wait(5)
            try:
                early = cancellation.result(timeout=0.2)
            except TimeoutError:
                early = None
            attach.set()
            assert started.wait(10)
            result = cancellation.result(timeout=10)
            assert result.cancel_requested is True
            assert early is None
        finally:
            attach.set()
            proceed.set()
            request.result(timeout=15)
        assert manager.catalog.get(identifier).state == "CANCELLED"


@pytest.mark.parametrize("fails", [False, True])
def test_repeated_asgi_cancellation_never_abandons_mutating_thread(
    fails: bool,
) -> None:
    """Check repeated asgi cancellation never abandons mutating thread.

    Args:
        fails: Whether to exercise the fails case.
    """
    entered, release, completed = Event(), Event(), Event()
    failure = OSError("mutation failed") if fails else None

    def mutation() -> None:
        """Provide mutation behavior for the test."""
        entered.set()
        assert release.wait(5)
        completed.set()
        if failure is not None:
            raise failure

    async def interrupted() -> None:
        """Provide interrupted behavior for the test."""
        task = asyncio.create_task(owned_thread(mutation))
        try:
            assert await asyncio.to_thread(entered.wait, 5)
            task.cancel("request cancelled")
            await asyncio.sleep(0)
            task.cancel()
            await asyncio.sleep(0)
            assert not task.done()
        finally:
            release.set()
        with pytest.raises(asyncio.CancelledError, match="request cancelled") as raised:
            await task
        assert completed.is_set()
        assert task.cancelled()
        assert raised.value.__cause__ is failure

    asyncio.run(interrupted())


def test_cancellation_during_helper_startup_is_durable(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Check cancellation during helper startup is durable.

    Args:
        tmp_path: Pytest-managed temporary workspace for the case.
        monkeypatch: Scoped fixture that restores changes after the test.
    """
    entered, release = Event(), Event()
    exchange = Session.exchange

    def hold_startup(
        session: Session, command: bytes, expected: str
    ) -> dict[str, object]:
        """Coordinate the hold startup step in the test.

        Args:
            session: Owned import helper session for the operation.
            command: Command sent to the owned helper.
            expected: Expected identity or comparison value for validation.

        Raises:
            RuntimeError: Startup test did not release helper.
        """
        result = exchange(session, command, expected)
        if command == b"go":
            entered.set()
            if not release.wait(10):
                raise RuntimeError("Startup test did not release helper")
        return result

    monkeypatch.setattr(Session, "exchange", hold_startup)
    body, headers, identifier = payload({"a.png": png()})
    with (
        TestClient(
            create_app(settings(tmp_path)), base_url="http://127.0.0.1"
        ) as client,
        ThreadPoolExecutor(max_workers=1) as executor,
    ):
        request = executor.submit(
            client.post, "/api/dataset-imports", content=body, headers=headers
        )
        try:
            assert entered.wait(10)
            cancellation = client.post(
                f"/api/dataset-imports/{identifier}/cancel",
                headers={"X-Tachyron-Request": "1"},
            )
            assert cancellation.status_code == 202
            assert cancellation.json()["cancel_requested"] is True
        finally:
            release.set()
            request.result(timeout=15)
        receipt = client.get(f"/api/dataset-imports/{identifier}").json()
        assert receipt["state"] == "CANCELLED"
        assert client.get("/api/datasets").json() == []


def test_unconfirmed_helper_termination_closes_admission(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Check unconfirmed helper termination closes admission.

    Args:
        tmp_path: Pytest-managed temporary workspace for the case.
        monkeypatch: Scoped fixture that restores changes after the test.
    """
    held: list[Session] = []
    stop = Session.stop

    def cannot_stop(session: Session) -> None:
        """Provide cannot stop behavior for the test.

        Args:
            session: Owned import helper session for the operation.

        Raises:
            DatasetImportError: Injected failure for this test path.
        """
        held.append(session)
        raise DatasetImportError("worker_unavailable", 503)

    body, headers, identifier = payload({"a.png": png()})
    with TestClient(
        create_app(settings(tmp_path)),
        base_url="http://127.0.0.1",
        raise_server_exceptions=False,
    ) as client:
        try:
            with monkeypatch.context() as fault:
                fault.setattr(Session, "stop", cannot_stop)
                response = client.post(
                    "/api/dataset-imports", content=body, headers=headers
                )
            assert response.status_code == 503
            receipt = client.get(f"/api/dataset-imports/{identifier}").json()
            assert receipt["state"] == "READY"
            rejected = client.post(
                "/api/jobs",
                json={"dataset_id": receipt["dataset"]["dataset_id"]},
                headers={"X-Tachyron-Request": "1"},
            )
            assert rejected.status_code == 503
            assert rejected.json() == {"detail": "coordinator_unavailable"}
        finally:
            for session in held:
                stop(session)


def request_scope(manager: Coordinator, headers: dict[str, str]) -> Scope:
    """Inject the real lifespan owner into a direct ASGI connection.

    Args:
        manager: Coordinator injected by the API request dependency.
        headers: Headers supplied by the current test fixture.
    """
    return {
        "type": "http",
        "http_version": "1.1",
        "asgi": {"version": "3.0"},
        "method": "POST",
        "scheme": "http",
        "path": "/api/dataset-imports",
        "raw_path": b"/api/dataset-imports",
        "query_string": b"",
        "headers": [
            (b"host", b"127.0.0.1"),
            *((k.lower().encode(), v.encode()) for k, v in headers.items()),
        ],
        "state": {"coordinator": manager},
        "server": ("127.0.0.1", 80),
        "client": ("127.0.0.1", 1234),
    }


@pytest.mark.parametrize("blocked", ["replay", "finish"])
def test_blocked_catalog_does_not_block_asgi_or_release_import_early(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, blocked: str
) -> None:
    """Check blocked catalog does not block asgi or release import early.

    Args:
        tmp_path: Pytest-managed temporary workspace for the case.
        monkeypatch: Scoped fixture that restores changes after the test.
        blocked: Blocked supplied by the current test fixture.
    """
    configuration = settings(tmp_path)
    manager = Coordinator(configuration)
    manager.start()
    _, headers, identifier = payload({"a.png": png()})
    digest = headers["X-Tachyron-Metadata-SHA256"]
    entered, release = Event(), Event()
    replay, finish = Catalog.replay, Catalog.finish

    def hold_replay(catalog: Catalog, key: str, value: str) -> Operation | None:
        """Coordinate the hold replay step in the test.

        Args:
            catalog: Managed dataset catalog that owns the import records.
            key: Lookup or idempotency key for the supplied record.
            value: Untrusted decoded value or candidate to validate.

        Returns:
            The matching result, or None when evidence is unavailable.
        """
        with catalog.transaction():
            entered.set()
            assert release.wait(5), "event loop did not resume during replay"
            return replay(catalog, key, value)

    def hold_finish(
        catalog: Catalog, key: str, code: str, index: int | None = None
    ) -> Operation | None:
        """Coordinate the hold finish step in the test.

        Args:
            catalog: Managed dataset catalog that owns the import records.
            key: Lookup or idempotency key for the supplied record.
            code: Machine-readable classification exposed by this result.
            index: Zero-based position within the manifest or retained sequence.

        Returns:
            The matching result, or None when evidence is unavailable.
        """
        with catalog.transaction():
            entered.set()
            assert release.wait(5), "event loop did not resume during finalization"
            return finish(catalog, key, code, index)

    if blocked == "replay":
        manager.catalog.create(identifier, digest)
        manager.catalog.finish(identifier, "upload_interrupted")
        monkeypatch.setattr(Catalog, "replay", hold_replay)
    else:
        monkeypatch.setattr(Catalog, "finish", hold_finish)

    async def connected() -> None:
        """Provide connected behavior for the test."""
        app = create_app(configuration)
        responses: list[Message] = []

        async def disconnected() -> Message:
            """Provide disconnected behavior for the test."""
            assert blocked == "finish", "an idempotent replay must not read the body"
            return {"type": "http.disconnect"}

        async def capture(message: Message) -> None:
            """Provide capture behavior for the test.

            Args:
                message: Public diagnostic text for the error.
            """
            responses.append(message)

        task = asyncio.create_task(
            app(request_scope(manager, headers), disconnected, capture)
        )
        try:
            assert await asyncio.to_thread(entered.wait, 10)
            health = request_scope(manager, {})
            health.update(method="GET", path="/health", raw_path=b"/health")
            await app(health, disconnected, capture)
            assert [
                message["status"]
                for message in responses
                if message["type"] == "http.response.start"
            ] == [200]
            assert not task.done()
            if blocked == "finish":
                task.cancel("cancel during receipt write")
                await asyncio.sleep(0)
                assert manager.import_session is not None
                assert not task.done()
        finally:
            release.set()
        if blocked == "finish":
            with pytest.raises(
                asyncio.CancelledError, match="cancel during receipt write"
            ):
                await task
        else:
            await task
            assert [
                message["status"]
                for message in responses
                if message["type"] == "http.response.start"
            ] == [200, 200]

    try:
        asyncio.run(connected())
        assert manager.import_session is None
        receipt = manager.catalog.get(identifier)
        assert receipt.state == "FAILED"
        assert receipt.error_code == "upload_interrupted"
        assert replay(manager.catalog, identifier, digest) == receipt
    finally:
        manager.close()


@pytest.mark.parametrize(
    ("published", "receipt_fails"), [(False, False), (True, False), (False, True)]
)
def test_asgi_cancellation_survives_import_cleanup_failure(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    published: bool,
    receipt_fails: bool,
) -> None:
    """Check asgi cancellation survives import cleanup failure.

    Args:
        tmp_path: Pytest-managed temporary workspace for the case.
        monkeypatch: Scoped fixture that restores changes after the test.
        published: Whether to exercise the published case.
        receipt_fails: Whether to exercise the receipt fails case.
    """
    configuration = settings(tmp_path)
    manager = Coordinator(configuration)
    manager.start()
    body, headers, identifier = payload({"a.png": png()})
    entered, release = Event(), Event()
    failure = OSError("import cleanup failed")
    receipt_failure = sqlite3.OperationalError("interruption receipt write failed")
    original = Session.close

    def close(session: Session) -> None:
        """Provide close behavior for the test.

        Args:
            session: Owned import helper session for the operation.
        """
        entered.set()
        assert release.wait(10)
        original(session)
        raise failure

    monkeypatch.setattr(Session, "close", close)

    if receipt_fails:

        def fail_finish(
            _catalog: Catalog, _identifier: str, code: str, index: int | None = None
        ) -> None:
            """Inject the fail finish scenario at this boundary.

            Args:
                _catalog: Catalog accepted for call compatibility and intentionally unused.
                _identifier: Identifier accepted for call compatibility and intentionally
                    unused.
                code: Machine-readable classification exposed by this result.
                index: Zero-based position within the manifest or retained sequence.
            """
            assert code == "server_interrupted"
            assert index is None
            raise receipt_failure

        monkeypatch.setattr(Catalog, "finish", fail_finish)

    async def connected() -> None:
        """Provide connected behavior for the test."""
        stalled = asyncio.Event()

        async def receive() -> Message:
            """Provide receive behavior for the test.

            Raises:
                AssertionError: test receive unexpectedly resumed.
            """
            if published:
                return {"type": "http.request", "body": body, "more_body": False}
            stalled.set()
            await asyncio.Event().wait()
            raise AssertionError("test receive unexpectedly resumed")

        async def send(_message: Message) -> None:
            """Provide send behavior for the test.

            Args:
                _message: Message accepted for call compatibility and intentionally unused.
            """
            pytest.fail("cancelled upload sent a response")

        task = asyncio.create_task(
            create_app(configuration)(request_scope(manager, headers), receive, send)
        )
        try:
            if not published:
                await asyncio.wait_for(stalled.wait(), 10)
                task.cancel("upload cancelled")
            assert await asyncio.to_thread(entered.wait, 10)
            session = manager.import_session
            assert session is not None
            assert session.process is not None
            if published:
                task.cancel("upload cancelled")
            await asyncio.sleep(0)
            assert not task.done()
        finally:
            release.set()
        with pytest.raises(asyncio.CancelledError, match="upload cancelled") as raised:
            await task
        cause = raised.value.__cause__
        if receipt_fails:
            failures = pytest.RaisesGroup(
                pytest.RaisesExc(
                    sqlite3.OperationalError,
                    check=lambda error: error is receipt_failure,
                ),
                pytest.RaisesExc(OSError, check=lambda error: error is failure),
            )
            assert failures.matches(cause), failures.fail_reason
        else:
            assert cause is failure
        assert task.cancelled()
        assert session.process is None
        assert manager.import_session is None

    try:
        asyncio.run(connected())
        receipt = manager.catalog.get(identifier)
        if receipt_fails:
            assert receipt.state == "RECEIVING"
        else:
            assert receipt.state == ("READY" if published else "FAILED")
        assert receipt.error_code == (
            None if published or receipt_fails else "server_interrupted"
        )
        assert (
            manager.catalog.replay(identifier, headers["X-Tachyron-Metadata-SHA256"])
            == receipt
        )
    finally:
        manager.close()


@pytest.mark.parametrize("failure", ["partial", "after-eof", "lost-response"])
def test_disconnect_boundary(tmp_path: Path, failure: str) -> None:
    """Check disconnect boundary.

    Args:
        tmp_path: Pytest-managed temporary workspace for the case.
        failure: Failure retained from the owned operation or supplied by the
            caller.
    """
    configuration = settings(tmp_path)
    manager = Coordinator(configuration)
    manager.start()
    body, headers, identifier = payload({"a.png": png()})

    async def connected() -> None:
        """Provide connected behavior for the test."""
        calls = 0

        async def receive() -> Message:
            """Provide receive behavior for the test."""
            nonlocal calls
            calls += 1
            if calls == 1:
                return {
                    "type": "http.request",
                    "body": body[:80] if failure == "partial" else body,
                    "more_body": failure == "partial",
                }
            return {"type": "http.disconnect"}

        async def send(message: Message) -> None:
            """Provide send behavior for the test.

            Args:
                message: Public diagnostic text for the error.

            Raises:
                OSError: Client connection lost after commit.
            """
            if failure == "lost-response" and message["type"] == "http.response.start":
                raise OSError("Client connection lost after commit")

        app = create_app(configuration)
        if failure == "lost-response":
            with pytest.raises(OSError, match="connection lost"):
                await app(request_scope(manager, headers), receive, send)
        else:
            await app(request_scope(manager, headers), receive, send)
        assert calls == (2 if failure == "partial" else 1)

    try:
        asyncio.run(connected())
        receipt = manager.catalog.get(identifier)
        assert receipt.state == ("FAILED" if failure == "partial" else "READY")
        assert len(manager.catalog.datasets()) == (0 if failure == "partial" else 1)
        assert manager.import_session is None
    finally:
        manager.close()
    restarted = Coordinator(configuration)
    restarted.start()
    try:
        assert restarted.catalog.get(identifier) == receipt
        assert len(restarted.catalog.datasets()) == (0 if failure == "partial" else 1)
    finally:
        restarted.close()


@pytest.mark.parametrize("action", ["cancel", "shutdown"])
def test_stalled_receive_observes_cancellation_and_shutdown(
    tmp_path: Path, action: str
) -> None:
    """Check stalled receive observes cancellation and shutdown.

    Args:
        tmp_path: Pytest-managed temporary workspace for the case.
        action: Action supplied by the current test fixture.
    """
    configuration = settings(tmp_path)
    manager = Coordinator(configuration)
    manager.start()
    _, headers, identifier = payload({"a.png": png()})

    async def connected() -> None:
        """Provide connected behavior for the test."""
        stalled = asyncio.Event()

        async def receive() -> Message:
            """Provide receive behavior for the test.

            Raises:
                RuntimeError: Unreachable receive.
            """
            stalled.set()
            await asyncio.Event().wait()
            raise RuntimeError("Unreachable receive")

        async def send(_message: Message) -> None:
            """Provide send behavior for the test.

            Args:
                _message: Message accepted for call compatibility and intentionally unused.
            """

        task = asyncio.create_task(
            create_app(configuration)(request_scope(manager, headers), receive, send)
        )
        await asyncio.wait_for(stalled.wait(), 10)
        if action == "shutdown":
            await asyncio.wait_for(asyncio.to_thread(manager.close), 5)
        else:
            session = manager.import_session
            assert session is not None
            assert session.cancel().cancel_requested
        await asyncio.wait_for(task, 5)

    try:
        asyncio.run(connected())
        if action == "cancel":
            assert manager.catalog.get(identifier).state == "CANCELLED"
            assert manager.import_session is None
    finally:
        if action == "cancel":
            manager.close()
    with TestClient(create_app(configuration), base_url="http://127.0.0.1") as client:
        assert (
            client.get(f"/api/dataset-imports/{identifier}").json()["state"]
            == "CANCELLED"
        )


def test_concurrent_keys_and_benchmark_admission_share_one_owner(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Check concurrent keys and benchmark admission share one owner.

    Args:
        tmp_path: Pytest-managed temporary workspace for the case.
        monkeypatch: Scoped fixture that restores changes after the test.
    """
    entered, release = Event(), Event()
    original = Session.start

    def hold(session: Session) -> None:
        """Coordinate the hold step in the test.

        Args:
            session: Owned import helper session for the operation.
        """
        original(session)
        entered.set()
        assert release.wait(10)

    monkeypatch.setattr(Session, "start", hold)
    body, headers, identifier = payload({"a.png": png()})
    with (
        TestClient(
            create_app(settings(tmp_path)), base_url="http://127.0.0.1"
        ) as client,
        ThreadPoolExecutor(max_workers=1) as executor,
    ):
        task = executor.submit(
            client.post, "/api/dataset-imports", content=body, headers=headers
        )
        try:
            assert entered.wait(10)
            replay = client.post("/api/dataset-imports", content=b"", headers=headers)
            assert replay.status_code == 200
            assert replay.json()["state"] == "RECEIVING"
            conflicting = client.post(
                "/api/dataset-imports",
                content=b"",
                headers={**headers, "X-Tachyron-Metadata-SHA256": "0" * 64},
            )
            assert conflicting.status_code == 409
            other, other_headers, _ = payload({"b.png": png()})
            assert (
                client.post(
                    "/api/dataset-imports", content=other, headers=other_headers
                ).status_code
                == 429
            )
            job = client.post(
                "/api/jobs",
                json={"dataset_id": "anything"},
                headers={"X-Tachyron-Request": "1"},
            )
            assert job.status_code == 409
            assert job.json()["detail"] == "import_in_progress"
        finally:
            release.set()
            result = task.result(timeout=15)
        assert result.status_code == 201
        receipt = client.get(f"/api/dataset-imports/{identifier}").json()
        assert receipt["state"] == "READY"


def test_atomic_job_import_admission_race(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Check atomic job import admission race.

    Args:
        tmp_path: Pytest-managed temporary workspace for the case.
        monkeypatch: Scoped fixture that restores changes after the test.
    """
    configuration = settings(tmp_path)
    source = tmp_path / "source"
    source.mkdir()
    (source / "a.png").write_bytes(png())
    manager = Coordinator(
        configuration.__class__(
            datasets={"tiny": source},
            data_dir=configuration.data_dir,
            dataset_dir=configuration.dataset_dir,
        )
    )
    # Keep the accepted job queued, so admission itself is tested without a benchmark.
    monkeypatch.setattr(manager, "_work", lambda: None)
    manager.start()
    manager._healthy = True
    barrier = Barrier(2)

    def admit(kind: str) -> str:
        """Provide admit behavior for the test.

        Args:
            kind: Lifecycle or telemetry event category.
        """
        barrier.wait(timeout=5)
        try:
            if kind == "job":
                manager.submit(RunRequest(dataset_id="tiny", tiny=True, repetitions=1))
            else:
                manager.begin_import(str(uuid4()), "0" * 64, "test")
        except (AdmissionError, DatasetImportError) as error:
            return error.code
        return kind

    try:
        with ThreadPoolExecutor(max_workers=2) as executor:
            job, upload = (
                executor.submit(admit, "job"),
                executor.submit(admit, "import"),
            )
            outcomes = {job.result(timeout=10), upload.result(timeout=10)}
        assert outcomes in ({"job", "workload_busy"}, {"import", "import_in_progress"})
    finally:
        if manager.import_session is not None:
            session = cast("Session", manager.import_session)
            session.cancel()
            manager.catalog.finish(session.identifier, "test_cancel")
            session.close()
            manager.release_import(session)
        manager.close()
