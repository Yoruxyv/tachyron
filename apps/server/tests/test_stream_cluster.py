# Copyright (c) 2026 Hans Valerie
"""Verify the fixed roster, fail-closed provisioning, and fresh namespace guard."""

import asyncio
import json
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from typing import cast
from unittest.mock import AsyncMock, Mock

import pytest
from nats.aio.client import Client
from nats.js import JetStreamContext
from nats.js.api import ClusterInfo, PeerInfo
from nats.js.errors import NotFoundError

from scripts import compose_stream_cluster as host
from scripts.compose_preflight import Docker, PreflightError, Selection
from tachyron.remote.stream import broker


def cluster() -> ClusterInfo:
    return ClusterInfo(
        name=broker.CLUSTER_NAME,
        leader="broker",
        replicas=[PeerInfo(name="broker2"), PeerInfo(name="broker3")],
    )


def test_dial_uses_fixed_cluster_roster(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    password = tmp_path / "password"
    password.write_text("fixture", encoding="ascii")
    connect = AsyncMock()
    monkeypatch.setattr(Client, "connect", connect)
    asyncio.run(
        broker.dial(broker.DEFAULT_SERVER, "consumer", password, clustered=True)
    )
    assert connect.await_args is not None
    assert connect.await_args.args[0] == [
        "nats://broker:4222",
        "nats://broker2:4222",
        "nats://broker3:4222",
    ]
    assert connect.await_args.kwargs["allow_reconnect"] is False
    with pytest.raises(ValueError, match="fixed broker roster"):
        asyncio.run(
            broker.dial("nats://other:4222", "consumer", password, clustered=True)
        )
    assert connect.await_count == 1


@pytest.mark.parametrize(
    "unsafe", ["foreign-advisory", "memory-consumer", "wrong-stream-replicas"]
)
def test_init_refuses_incompatible_state_before_creating_missing_resources(
    unsafe: str,
) -> None:
    ingress, advisory = broker._stream_configs(clustered=True)
    durable = broker._consumer_config(clustered=True)
    wrong_group = replace(cluster(), leader="unknown")
    absent = NotFoundError()
    states: dict[
        str, tuple[NotFoundError | SimpleNamespace, NotFoundError | SimpleNamespace]
    ] = {
        "foreign-advisory": (
            absent,
            SimpleNamespace(config=advisory, cluster=wrong_group),
        ),
        "memory-consumer": (SimpleNamespace(config=ingress, cluster=cluster()), absent),
        "wrong-stream-replicas": (
            SimpleNamespace(config=replace(ingress, num_replicas=1)),
            absent,
        ),
    }
    create = AsyncMock()
    js = cast(
        "JetStreamContext",
        SimpleNamespace(
            stream_info=AsyncMock(side_effect=states[unsafe]),
            consumer_info=AsyncMock(
                return_value=SimpleNamespace(
                    config=replace(durable, mem_storage=True), cluster=cluster()
                )
            ),
            add_stream=create,
            _api_request=create,
        ),
    )
    with pytest.raises(ValueError, match=r"profile|roster|policy"):
        asyncio.run(broker.initialize(js, clustered=True))
    create.assert_not_awaited()


def test_fresh_consumer_request_is_create_only() -> None:
    ingress, advisory = broker._stream_configs(clustered=True)
    stream = SimpleNamespace(config=ingress, cluster=cluster())
    alerts = SimpleNamespace(config=advisory, cluster=cluster())
    durable = SimpleNamespace(
        config=broker._consumer_config(clustered=True), cluster=cluster()
    )
    create = AsyncMock()
    add = AsyncMock(side_effect=[stream, alerts])
    js = cast(
        "JetStreamContext",
        SimpleNamespace(
            stream_info=AsyncMock(
                side_effect=[NotFoundError(), NotFoundError(), stream, alerts]
            ),
            consumer_info=AsyncMock(side_effect=[NotFoundError(), durable]),
            add_stream=add,
            _api_request=create,
        ),
    )
    asyncio.run(broker.initialize(js, clustered=True))
    assert add.await_count == 2
    assert create.await_args is not None
    subject, body = create.await_args.args
    assert (
        subject
        == f"$JS.API.CONSUMER.CREATE.{broker.STREAM}.{broker.CONSUMER}.tachyron.ingress.*"
    )
    assert json.loads(body)["action"] == "create"
    assert json.loads(body)["config"]["num_replicas"] == 3


@pytest.mark.parametrize(("phase", "owned"), [("clear", True), ("ambiguous", False)])
def test_cluster_destination_refuses_owned_or_occupied_project(
    phase: str, owned: bool, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        host.ownership, "receipt_path", Mock(return_value=tmp_path / "receipt")
    )
    monkeypatch.setattr(host.ownership, "require_no_transition", Mock())
    monkeypatch.setattr(
        host.ownership,
        "read_receipt",
        Mock(return_value={"resources": None} if owned else None),
    )
    monkeypatch.setattr(host, "inventory", Mock(return_value=(phase, False)))
    plan = Selection("stream", "fixture", False, False, False, None)
    with pytest.raises(PreflightError, match="cluster-destination"):
        host.require_clear(cast("Docker", Mock()), plan)
