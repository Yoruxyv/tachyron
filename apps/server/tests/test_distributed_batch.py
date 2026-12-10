# Copyright (c) 2026 Hans Valerie
"""Regression checks for durable scheduling and publication crash windows."""

from __future__ import annotations

import sys
from collections.abc import Generator
from contextlib import contextmanager
from dataclasses import dataclass, field
from io import BytesIO
from pathlib import Path
from types import SimpleNamespace
from typing import cast
from uuid import uuid4

import grpc
import pytest
from google.protobuf.wrappers_pb2 import BytesValue
from PIL import Image

from tachyron.processing import TransformConfig, build_manifest
from tachyron.remote import wire
from tachyron.remote.coordinator import listener
from tachyron.remote.durable import DurableBatch
from tachyron.remote.ledger import Ledger, Task, _Driver, _Session, _Statements
from tachyron.remote.storage import IntegrityError, Volume, own_volume
from tests.test_remote_workers import (
    Lab,
    call,
    issue,
    metadata,
    new_claim,
    registration,
    rejected,
    upload,
)

pytestmark = pytest.mark.skipif(sys.platform != "linux", reason="Linux durable volume")


@dataclass
class _Ledger:
    """Test the real coordinator and volume with controlled ledger outcomes."""

    tasks: dict[int, Task] = field(default_factory=dict[int, Task])
    seal: str = ""
    lose_terminal_reply: bool = False

    def admit(self, batch: str, seal: str, *, resume: bool) -> None:
        assert batch == "workload"
        assert not resume or self.seal == seal
        self.seal = seal

    def recover(self, batch: str, count: int, *, resume: bool) -> dict[int, Task]:
        assert batch == "workload"
        if resume:
            assert count == len(self.tasks)
        else:
            self.tasks = {i: Task() for i in range(count)}
        return dict(self.tasks)

    def write(self, batch: str, ordinal: int, before: Task, after: Task) -> None:
        assert batch == "workload"
        assert self.tasks[ordinal] == before
        self.tasks[ordinal] = after
        if self.lose_terminal_reply and after.state == "succeeded":
            raise wire.IndeterminateError("Fixture withheld terminal write outcome")


@contextmanager
def _run(
    root: Path,
    ledger: _Ledger,
    *,
    resume: bool = False,
    second_image: bool = False,
    calibration: bool = False,
) -> Generator[tuple[DurableBatch, Lab]]:
    source = root / "source"
    state = root / "state"
    if not resume:
        source.mkdir()
        state.mkdir()
        if calibration:
            for cohort, color in (("calibration", "blue"), ("evaluation", "green")):
                folder = source / cohort / "small"
                folder.mkdir(parents=True)
                with Image.new("RGB", (20, 20), color) as image:
                    image.save(folder / "image.png")
        else:
            with Image.new("RGB", (20, 20), "blue") as image:
                image.save(source / "image.png")
                if second_image:
                    image.save(source / "second.png")
    ca = issue("coordinator-ca")
    server = issue("localhost", ca)
    workers = (issue("one", ca), issue("two", ca))
    pins = {
        name: wire.fingerprint(cert.pem())
        for name, cert in zip(("one", "two"), workers, strict=True)
    }
    with own_volume(state) as volume:
        identity = None if resume else build_manifest(source)
        batch = DurableBatch(
            cast("Ledger", ledger),
            volume,
            "workload",
            identity,
            TransformConfig(8, 8),
            pins,
            capacity_calibration=calibration,
        )
        credentials = grpc.ssl_server_credentials(
            [(server.key(), server.pem())], ca.pem(), require_client_auth=True
        )
        with listener(batch, "127.0.0.1:0", credentials) as port:
            yield batch, Lab(batch, f"localhost:{port}", ca, workers)


def _output() -> bytes:
    data = BytesIO()
    with Image.new("L", (8, 8), 29) as image:
        image.save(data, format="PNG")
    return data.getvalue()


def _send(channel: grpc.Channel, session: str, claim: str) -> str:
    data = _output()
    receipt = upload(channel)(
        iter((BytesValue(value=data),)),
        timeout=3,
        metadata=metadata(session, claim, data),
    )
    return wire.text(receipt, "state")


@pytest.mark.parametrize("failure", ["commit", "expose", "none"])
def test_calibration_samples_only_verified_first_publication(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, failure: str
) -> None:
    ledger = _Ledger(lose_terminal_reply=failure == "commit")

    def broken_exposure(
        _volume: Volume,
        _candidate: Path,
        _entry: object,
        _size: int,
        _digest: str,
    ) -> None:
        raise OSError("Fixture interrupted exposure")

    with (
        _run(tmp_path, ledger, calibration=True) as (batch, lab),
        lab.channel(lab.workers[0]) as client,
    ):
        if failure == "expose":
            monkeypatch.setattr(Volume, "expose", broken_exposure)
        session, claim = new_claim(client)
        if failure == "none":
            assert _send(client, session, claim) == "succeeded"
            assert _send(client, session, claim) == "succeeded"
            assert len(list(batch.volume.results.iterdir())) == 1
            assert batch.calibration is not None
            assert len(batch.calibration.samples["one"]["small"]) == 1
        else:
            rejected(grpc.StatusCode.UNAVAILABLE, lambda: _send(client, session, claim))
            assert ledger.tasks[0].state == "succeeded"
            assert batch.calibration is not None
            assert batch.calibration.samples["one"] == {}
            assert not list(batch.volume.results.iterdir())


def test_calibration_overload_preserves_existing_retry(tmp_path: Path) -> None:
    ledger = _Ledger()
    with (
        _run(tmp_path, ledger, calibration=True) as (batch, lab),
        lab.channel(lab.workers[0]) as client,
    ):
        session, claim = new_claim(client)
        request = wire.record(session=session, claim=claim, code="resource_limit")
        result = call(client, "Fail")(request, timeout=3)
        assert wire.text(result, "state") == "resource_limit"
        assert ledger.tasks[0].state == "queued"
        assert ledger.tasks[0].attempt == 1
        report = batch.calibration_report(stopped=False)
        assert report is not None
        assert report["reason"] == "resource_limit"
        assert "predicted_seconds" not in report
        evaluation_session, evaluation_token = new_claim(client)
        assert ledger.tasks[1].state == "active"
        assert _send(client, evaluation_session, evaluation_token) == "succeeded"
        retry_session, retry_token = new_claim(client)
        assert retry_token != claim
        assert ledger.tasks[0].attempt == 2
        assert _send(client, retry_session, retry_token) == "succeeded"


def test_calibration_detects_replaced_incarnation_between_claims(
    tmp_path: Path,
) -> None:
    ledger = _Ledger()
    with (
        _run(tmp_path, ledger, calibration=True) as (batch, lab),
        lab.channel(lab.workers[0]) as client,
    ):
        hello = call(client, "Register")
        first, second = (hello(registration(), timeout=3) for _ in range(2))
        assert wire.uuid_field(first, "session") != wire.uuid_field(second, "session")
        report = batch.calibration_report(stopped=False)
        assert report is not None
        assert report["reason"] == "membership_changed"
        assert "predicted_seconds" not in report
        assert ledger.tasks[0].state == "queued"


def test_uncertain_commit_recovers_one_output(tmp_path: Path) -> None:
    ledger = _Ledger(lose_terminal_reply=True)
    with _run(tmp_path, ledger) as (batch, lab), lab.channel(lab.workers[0]) as first:
        session, claim = new_claim(first)
        rejected(grpc.StatusCode.UNAVAILABLE, lambda: _send(first, session, claim))
        assert list(batch.volume.results.iterdir()) == []
        assert len(list(batch.volume.candidates.iterdir())) == 1
        with pytest.raises(wire.IndeterminateError):
            batch.done()
    with _run(tmp_path, ledger, resume=True) as (recovered, _):
        assert recovered.done()
        assert recovered.results == {"image.png": ("succeeded", "one")}
        assert [path.read_bytes() for path in recovered.volume.results.iterdir()] == [
            _output()
        ]
        assert ledger.tasks[0].attempt == 1


def test_expiry_fences_previous_owner_and_replays_result(tmp_path: Path) -> None:
    ledger = _Ledger()
    with (
        _run(tmp_path, ledger) as (batch, lab),
        lab.channel(lab.workers[0]) as first,
        lab.channel(lab.workers[1]) as second,
    ):
        session, claim = new_claim(first)
        old = ledger.tasks[0]
        rejected(
            grpc.StatusCode.FAILED_PRECONDITION,
            lambda: call(first, "Register")(registration(), timeout=3),
        )
        heartbeat = wire.record(session=session, claim=claim, available=0)
        call(first, "Heartbeat")(heartbeat, timeout=3)
        assert ledger.tasks[0].revision > old.revision
        batch.claims[claim].expires = 0
        other_session, other_claim = new_claim(second, "two")
        assert ledger.tasks[0].attempt == 2
        assert ledger.tasks[0].fence != old.fence
        rejected(
            grpc.StatusCode.FAILED_PRECONDITION, lambda: _send(first, session, claim)
        )
        assert _send(second, other_session, other_claim) == "succeeded"
        assert _send(second, other_session, other_claim) == "succeeded"
        assert len(list(batch.volume.results.iterdir())) == 1


def test_heartbeat_cannot_renew_lease_that_expires_during_sweep(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ledger = _Ledger()
    with _run(tmp_path, ledger) as (batch, lab), lab.channel(lab.workers[0]) as client:
        session, claim = new_claim(client)
        sweep = batch._expire

        def sweep_then_expire() -> None:
            sweep()
            batch.claims[claim].expires = 0

        monkeypatch.setattr(batch, "_expire", sweep_then_expire)
        request = wire.record(session=session, claim=claim, available=0)
        reply = call(client, "Heartbeat")(request, timeout=3)
        assert wire.text(reply, "state") == "indeterminate"
        assert ledger.tasks[0].state == "queued"


def test_recovery_cleans_uncommitted_candidate_and_fences_boot(tmp_path: Path) -> None:
    ledger = _Ledger()
    with _run(tmp_path, ledger) as (batch, lab), lab.channel(lab.workers[0]) as client:
        session, claim = new_claim(client)
        (batch.volume.candidates / f"0-1-{claim}.png").write_bytes(_output())
        (batch.volume.candidates / ".remote-12345678").write_bytes(b"partial")
        with (
            pytest.raises(ValueError, match="already owned"),
            own_volume(batch.volume.root),
        ):
            pytest.fail("Competing coordinator acquired the live volume")
        assert session == ledger.tasks[0].session
    with _run(tmp_path, ledger, resume=True) as (recovered, lab):
        assert not list(recovered.volume.candidates.iterdir())
        with lab.channel(lab.workers[0]) as client:
            pull = wire.record(session=session, request=uuid4().hex)
            rejected(
                grpc.StatusCode.PERMISSION_DENIED,
                lambda: call(client, "Pull")(pull, timeout=3),
            )
            _, next_claim = new_claim(client)
        assert next_claim != claim
        assert ledger.tasks[0].attempt == 2
        recovered.cancel()
        assert ledger.tasks[0].state == "cancelled"
        revision = ledger.tasks[0].revision
        recovered.cancel()
        assert ledger.tasks[0].revision == revision
    with _run(tmp_path, ledger, resume=True) as (batch, _):
        assert batch.done()
        assert batch.results == {"image.png": ("cancelled", "one")}


def test_committed_candidate_is_required_even_if_result_exists(tmp_path: Path) -> None:
    ledger = _Ledger()
    with _run(tmp_path, ledger) as (batch, lab), lab.channel(lab.workers[0]) as client:
        session, claim = new_claim(client)
        assert _send(client, session, claim) == "succeeded"
        (batch.volume.candidates / f"0-1-{claim}.png").unlink()
    with (
        pytest.raises(IntegrityError, match="missing"),
        _run(tmp_path, ledger, resume=True),
    ):
        pytest.fail("Missing committed candidate passed recovery")


def test_retry_budget_is_persisted_and_terminal(tmp_path: Path) -> None:
    ledger = _Ledger()
    with _run(tmp_path, ledger) as (batch, lab), lab.channel(lab.workers[0]) as client:
        for attempt in range(1, 4):
            session, claim = new_claim(client)
            fail = call(client, "Fail")
            request = wire.record(session=session, claim=claim, code="worker_failed")
            assert wire.text(fail(request, timeout=3), "state") == "worker_failed"
            assert ledger.tasks[0].attempt == attempt
        assert batch.done()
        assert batch.results == {"image.png": ("exhausted", "one")}
    with _run(tmp_path, ledger, resume=True) as (recovered, _):
        assert recovered.done()
        assert ledger.tasks[0].attempt == 3


def test_corrupt_committed_candidate_blocks_other_relinks(tmp_path: Path) -> None:
    ledger = _Ledger()
    with (
        _run(tmp_path, ledger, second_image=True) as (batch, lab),
        lab.channel(lab.workers[0]) as client,
    ):
        for _ in range(2):
            assert _send(client, *new_claim(client)) == "succeeded"
        output_paths = list(batch.volume.results.iterdir())
        assert len(output_paths) == 2
        for path in output_paths:
            path.unlink()
        (batch.volume.candidates / f"1-1-{ledger.tasks[1].fence}.png").unlink()
    with (
        pytest.raises(IntegrityError, match="missing"),
        _run(tmp_path, ledger, resume=True),
    ):
        pytest.fail("Corrupt roster passed recovery")
    assert not any(path.exists() for path in output_paths)


def test_success_replay_requires_committed_bytes(tmp_path: Path) -> None:
    ledger = _Ledger()
    with _run(tmp_path, ledger) as (batch, lab), lab.channel(lab.workers[0]) as client:
        session, claim = new_claim(client)
        assert _send(client, session, claim) == "succeeded"
        (result,) = batch.volume.results.iterdir()
        result.unlink()
        rejected(grpc.StatusCode.DATA_LOSS, lambda: _send(client, session, claim))
        assert ledger.tasks[0].state == "succeeded"
        with pytest.raises(wire.IndeterminateError):
            batch.done()


def test_uncertain_cancel_intent_blocks_dispatch_and_recovers(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    original = Volume.mark_cancelled

    def lose_sync_status(volume: Volume) -> None:
        original(volume)
        raise OSError("Fixture withheld cancellation durability confirmation")

    ledger = _Ledger()
    with _run(tmp_path, ledger) as (batch, lab), lab.channel(lab.workers[0]) as client:
        monkeypatch.setattr(Volume, "mark_cancelled", lose_sync_status)
        hello = call(client, "Register")(registration(), timeout=3)
        session = wire.uuid_field(hello, "session")
        with pytest.raises(wire.IndeterminateError, match="Cancellation intent"):
            batch.cancel()
        request = wire.record(session=session, request=uuid4().hex)
        rejected(
            grpc.StatusCode.UNAVAILABLE,
            lambda: call(client, "Pull")(request, timeout=3),
        )
        assert ledger.tasks[0] == Task()
    with _run(tmp_path, ledger, resume=True) as (batch, _):
        assert batch.done()
        assert ledger.tasks[0].state == "cancelled"
        assert ledger.tasks[0].attempt == 0


def test_volume_cannot_be_its_own_input_source(tmp_path: Path) -> None:
    with own_volume(tmp_path) as volume:
        source = volume.inputs / ("a" * 64)
        source.write_bytes(b"keep this input")
        manifest = build_manifest(volume.inputs)
        with pytest.raises(ValueError, match="must be separate"):
            volume.seal("workload", manifest, TransformConfig(8, 8))
        assert source.read_bytes() == b"keep this input"


@pytest.mark.parametrize(
    ("outcomes", "expected", "success"),
    [
        (["timeout", "after"], ["write", "serial"], True),
        (["timeout", "before", "applied"], ["write", "serial", "write"], True),
        (["timeout", "conflict"], ["write", "serial"], False),
        (["timeout", "timeout"], ["write", "serial"], False),
        (
            ["timeout", "before", "timeout", "before"],
            ["write", "serial", "write", "serial"],
            False,
        ),
    ],
)
def test_cassandra_reconciliation_uses_serial_read_before_retry(
    outcomes: list[str], expected: list[str], success: bool
) -> None:
    before, after = Task(), Task(revision=1, attempt=1, state="active")
    remaining = iter(outcomes)
    calls: list[str] = []

    def execute(
        statement: SimpleNamespace, _params: object, *, timeout: float
    ) -> object:
        assert timeout > 0
        assert statement.serial_consistency_level == 9
        query = cast("str", statement.query)
        select = query.startswith("SELECT")
        assert statement.consistency_level == (9 if select else 6)
        calls.append("serial" if select else "write")
        event = next(remaining)
        if event == "timeout":
            raise TimeoutError("Fixture lost confirmation")
        if select:
            rows = {
                "before": before.encode(),
                "after": after.encode(),
                "conflict": "different",
            }
            return [SimpleNamespace(payload=rows[event])]
        assert event == "applied"
        return SimpleNamespace(was_applied=True)

    adapter = Ledger(
        cast("_Session", SimpleNamespace(execute=execute)),
        cast(
            "_Driver",
            SimpleNamespace(
                ConsistencyLevel=SimpleNamespace(LOCAL_QUORUM=6, LOCAL_SERIAL=9)
            ),
        ),
        cast(
            "_Statements",
            SimpleNamespace(
                SimpleStatement=lambda query, **kwargs: SimpleNamespace(
                    query=query, **kwargs
                )
            ),
        ),
        (TimeoutError,),
    )
    if success:
        adapter.write("workload", 0, before, after)
    else:
        with pytest.raises(wire.IndeterminateError):
            adapter.write("workload", 0, before, after)
    assert calls == expected
