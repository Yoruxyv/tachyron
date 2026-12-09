# Copyright (c) 2026 Hans Valerie
"""Test durable ingress, acknowledgement and retention boundaries."""

import asyncio
import sys
from dataclasses import replace
from pathlib import Path
from threading import Event as StopEvent
from types import SimpleNamespace
from typing import cast
from unittest.mock import AsyncMock, Mock
from uuid import UUID, uuid4

import pytest
from nats.aio.client import Client
from nats.aio.msg import Msg
from nats.errors import NoServersError
from nats.errors import TimeoutError as NATSTimeout
from nats.js import JetStreamContext
from nats.js.api import PubAck
from nats.js.errors import APIError

from tachyron.remote import wire
from tachyron.remote.ledger import Ledger, Task
from tachyron.remote.storage import BatchConflictError, IntegrityError
from tachyron.remote.stream import consumer
from tachyron.remote.stream.broker import _submit, dial, publish
from tachyron.remote.stream.consumer import StreamState, Workers, _delivery, reconcile
from tachyron.remote.stream.events import STREAM, Event, stage


def event() -> Event:
    return Event("producer1", uuid4().hex, 0, b"image bytes")


def test_dial_exits_when_the_only_broker_refuses_connection(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    password = tmp_path / "password"
    password.write_text("test-password", encoding="utf8")
    connect = AsyncMock(side_effect=ConnectionRefusedError)
    monkeypatch.setattr(Client, "_connect_to_server", connect)

    with pytest.raises(NoServersError):
        asyncio.run(
            asyncio.wait_for(dial("nats://broker:4222", "operator", password), 5)
        )
    assert connect.await_count == 2


def test_bound_subject_and_immutable_identity() -> None:
    original = event()
    assert Event.decode(original.subject, original.encode()) == original
    assert (
        Event.decode("tachyron.ingress.producer2", original.encode()).key
        != original.key
    )
    assert replace(original, generation=1).key != original.key
    conflict = replace(original, image=b"replacement")
    assert conflict.key == original.key
    assert conflict.transport_id != original.transport_id
    with pytest.raises(ValueError, match="digest"):
        Event.decode(original.subject, original.encode() + b"changed")
    with pytest.raises(ValueError, match="ingress subject"):
        Event.decode("other.producer1", original.encode())


def test_rgb_event_keeps_a_distinct_versioned_identity() -> None:
    gray = Event("producer1", "1" * 32, 0, b"image bytes")
    rgb = replace(gray, pipeline=wire.RGB_PIPELINE)
    assert Event.decode(rgb.subject, rgb.encode()) == rgb
    assert rgb.key != gray.key
    assert rgb.transport_id != gray.transport_id
    assert gray.key == "31fd2e203e6152838b66792decc557e9"


@pytest.mark.skipif(sys.platform != "linux", reason="Linux stream directory fsync")
def test_rgb_outbox_and_consumer_cannot_be_rebound(tmp_path: Path) -> None:
    source = tmp_path / "image"
    source.write_bytes(b"image bytes")
    outbox = tmp_path / "outbox"
    state_root = tmp_path / "state"
    outbox.mkdir()
    state_root.mkdir()
    event_id = uuid4()
    rgb = stage(outbox, "producer1", event_id, 0, source, wire.RGB_PIPELINE)
    assert stage(outbox, "producer1", event_id, 0, None, wire.RGB_PIPELINE) == rgb
    with pytest.raises(ValueError, match="different pipeline"):
        stage(outbox, "producer1", event_id, 0, source)
    state = StreamState.open(state_root, wire.RGB_PIPELINE)
    assert StreamState.open(state_root, wire.RGB_PIPELINE) == state
    with pytest.raises(ValueError, match="different pipeline"):
        StreamState.open(state_root)
    with pytest.raises(BatchConflictError, match="differs"):
        state.admit(replace(rgb, pipeline=wire.PIPELINE))
    assert not list(state.events.iterdir())
    assert state.admit(rgb).name == rgb.key


@pytest.mark.skipif(sys.platform != "linux", reason="Linux outbox directory fsync")
def test_outbox_survives_restart_and_refuses_changed_bytes(tmp_path: Path) -> None:
    image = tmp_path / "image.png"
    image.write_bytes(b"same bytes")
    data = event()
    staged = stage(tmp_path, data.producer, uuid4(), data.generation, image)
    identifier = UUID(staged.event_id)
    assert stage(tmp_path, data.producer, identifier, data.generation, None) == staged
    image.write_bytes(b"different")
    with pytest.raises(ValueError, match="different bytes"):
        stage(tmp_path, data.producer, identifier, data.generation, image)


@pytest.mark.skipif(sys.platform != "linux", reason="Linux outbox directory fsync")
def test_indeterminate_publish_cannot_be_overwritten_by_rejection(
    tmp_path: Path,
) -> None:
    data = event()
    full = APIError(code=503, err_code=10077, description="maximum bytes exceeded")
    send = AsyncMock(
        side_effect=[NATSTimeout(), full, full, PubAck(stream=STREAM, seq=5)]
    )
    broker = cast("JetStreamContext", SimpleNamespace(publish=send))
    first = asyncio.run(publish(broker, tmp_path, data, replay=False))
    assert first.status == "indeterminate"
    retry = asyncio.run(publish(broker, tmp_path, data, replay=False))
    assert retry.status == "indeterminate"
    confirmed = asyncio.run(publish(broker, tmp_path, data, replay=False))
    assert confirmed.status == "accepted"
    assert confirmed.sequence == 5
    assert asyncio.run(publish(broker, tmp_path, data, replay=False)) == confirmed
    assert send.await_count == 4
    assert all(
        call.kwargs["headers"] == {"Nats-Msg-Id": data.transport_id}
        for call in send.call_args_list
    )


def test_first_explicit_capacity_refusal_is_rejection() -> None:
    full = APIError(code=503, err_code=10077, description="maximum messages exceeded")
    send = AsyncMock(side_effect=full)
    broker = cast("JetStreamContext", SimpleNamespace(publish=send))
    receipt = asyncio.run(_submit(broker, event(), uncertain=False))
    assert receipt.status == "rejected"
    assert send.await_count == 1


@pytest.mark.skipif(sys.platform != "linux", reason="Linux outbox directory fsync")
def test_cached_and_replayed_receipts_do_not_count_as_new_ingress(
    tmp_path: Path,
) -> None:
    data = event()
    send = AsyncMock(
        side_effect=[PubAck(stream=STREAM, seq=1), PubAck(stream=STREAM, seq=2)]
    )
    broker = cast("JetStreamContext", SimpleNamespace(publish=send))
    first: list[str] = []
    assert (
        asyncio.run(
            publish(broker, tmp_path, data, replay=False, on_accept=first.append)
        ).sequence
        == 1
    )
    assert first == [data.key]
    restarted: list[str] = []
    assert (
        asyncio.run(
            publish(broker, tmp_path, data, replay=False, on_accept=restarted.append)
        ).sequence
        == 1
    )
    assert (
        asyncio.run(
            publish(broker, tmp_path, data, replay=True, on_accept=restarted.append)
        ).sequence
        == 2
    )
    assert restarted == []


@pytest.mark.parametrize("fresh_offer_fits", [True, False])
def test_duplicate_puback_requires_fresh_acceptance(fresh_offer_fits: bool) -> None:
    data = event()
    full = APIError(code=503, err_code=10077, description="maximum bytes exceeded")
    send = AsyncMock(
        side_effect=[
            PubAck(stream=STREAM, seq=10, duplicate=True),
            PubAck(stream=STREAM, seq=11) if fresh_offer_fits else full,
        ]
    )
    broker = cast("JetStreamContext", SimpleNamespace(publish=send))
    receipt = asyncio.run(_submit(broker, data, uncertain=False))
    assert (receipt.status, receipt.sequence) == (
        ("accepted", 11) if fresh_offer_fits else ("indeterminate", None)
    )
    assert [call.kwargs["headers"] for call in send.await_args_list] == [
        {"Nats-Msg-Id": data.transport_id},
        {},
    ]
    assert all(
        call.args == (data.subject, data.encode()) for call in send.await_args_list
    )


@pytest.mark.parametrize(
    "error",
    [wire.IndeterminateError("serial read unavailable"), BatchConflictError("changed")],
)
def test_unverified_delivery_is_never_acknowledged(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, error: Exception
) -> None:
    data = event()
    ack, nak = AsyncMock(), AsyncMock()
    message = cast(
        "Msg",
        SimpleNamespace(
            subject=data.subject,
            data=data.encode(),
            metadata=SimpleNamespace(sequence=SimpleNamespace(stream=1)),
            ack_sync=ack,
            nak=nak,
        ),
    )
    settle = AsyncMock(side_effect=error)
    monkeypatch.setattr(consumer, "_settle_delivery", settle)
    options = (
        message,
        StreamState.open(tmp_path),
        cast("Ledger", Mock()),
        cast("Workers", Mock()),
        StopEvent(),
    )
    if isinstance(error, BatchConflictError):
        assert (
            asyncio.run(_delivery(*options))["status"] == "identity_conflict_retained"
        )
        nak.assert_awaited_once()
    else:
        with pytest.raises(wire.IndeterminateError):
            asyncio.run(_delivery(*options))
    ack.assert_not_awaited()


def test_ack_occurs_after_verified_outcome(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    data = event()
    settle = AsyncMock(return_value=Task(revision=2, attempt=1, state="succeeded"))

    def ack(*, timeout: int) -> None:
        assert timeout == 2
        settle.assert_awaited_once()

    message = cast(
        "Msg",
        SimpleNamespace(
            subject=data.subject,
            data=data.encode(),
            metadata=SimpleNamespace(sequence=SimpleNamespace(stream=1)),
            ack_sync=AsyncMock(side_effect=ack),
        ),
    )
    monkeypatch.setattr(consumer, "_settle_delivery", settle)
    result = asyncio.run(
        _delivery(
            message,
            StreamState.open(tmp_path),
            cast("Ledger", Mock()),
            cast("Workers", Mock()),
            StopEvent(),
        )
    )
    assert result["status"] == "acknowledged"


def test_lost_ack_confirmation_surfaces_and_redelivery_rechecks_outcome(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    data = event()
    task = Task(revision=2, attempt=1, state="succeeded")
    settle = AsyncMock(return_value=task)
    lost_ack, confirmed_ack = AsyncMock(side_effect=NATSTimeout()), AsyncMock()
    nak = AsyncMock()
    monkeypatch.setattr(consumer, "_settle_delivery", settle)
    state = StreamState.open(tmp_path)
    ledger, workers = cast("Ledger", Mock()), cast("Workers", Mock())

    def delivery(ack: AsyncMock) -> dict[str, object]:
        message = cast(
            "Msg",
            SimpleNamespace(
                subject=data.subject,
                data=data.encode(),
                metadata=SimpleNamespace(sequence=SimpleNamespace(stream=1)),
                ack_sync=ack,
                nak=nak,
            ),
        )
        return asyncio.run(_delivery(message, state, ledger, workers, StopEvent()))

    with pytest.raises(NATSTimeout):
        delivery(lost_ack)
    lost_ack.assert_awaited_once_with(timeout=2)
    assert '"status": "ack_indeterminate"' in capsys.readouterr().out
    assert delivery(confirmed_ack)["attempt"] == task.attempt
    confirmed_ack.assert_awaited_once_with(timeout=2)
    assert settle.await_count == 2
    nak.assert_not_awaited()


def test_prune_checks_ack_floor_and_leaves_unresolved_records(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    verify = Mock(side_effect=[None, Task(revision=2, attempt=1, state="succeeded")])
    checkpoint = AsyncMock(
        return_value=(None, SimpleNamespace(ack_floor=SimpleNamespace(stream_seq=2)))
    )
    monkeypatch.setattr(consumer, "_existing_outcome", verify)
    monkeypatch.setattr(consumer, "_retained_event", AsyncMock(return_value=event()))
    monkeypatch.setattr(consumer, "check_profile", checkpoint)
    delete = AsyncMock(return_value=True)
    broker = cast("JetStreamContext", SimpleNamespace(delete_msg=delete))
    state = StreamState.open(tmp_path)
    ledger = cast("Ledger", Mock())
    with pytest.raises(ValueError, match="ACK floor"):
        asyncio.run(reconcile(broker, state, ledger, 1, 3, prune=True))
    asyncio.run(reconcile(broker, state, ledger, 1, 2, prune=True))
    delete.assert_awaited_once_with(STREAM, 2)


@pytest.mark.parametrize(
    "error", [BatchConflictError("changed"), IntegrityError("lost")]
)
def test_prune_checks_retained_identity_and_bytes_below_ack_floor(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, error: ValueError
) -> None:
    checkpoint = AsyncMock(
        return_value=(None, SimpleNamespace(ack_floor=SimpleNamespace(stream_seq=9)))
    )
    monkeypatch.setattr(consumer, "check_profile", checkpoint)
    monkeypatch.setattr(consumer, "_retained_event", AsyncMock(return_value=event()))
    monkeypatch.setattr(consumer, "_existing_outcome", Mock(side_effect=error))
    delete = AsyncMock(return_value=True)
    broker = cast("JetStreamContext", SimpleNamespace(delete_msg=delete))
    state = StreamState.open(tmp_path)
    ledger = cast("Ledger", Mock())
    if isinstance(error, BatchConflictError):
        asyncio.run(reconcile(broker, state, ledger, 8, 8, prune=True))
    else:
        with pytest.raises(IntegrityError, match="lost"):
            asyncio.run(reconcile(broker, state, ledger, 8, 8, prune=True))
    delete.assert_not_awaited()
