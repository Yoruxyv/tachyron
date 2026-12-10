# Copyright (c) 2026 Hans Valerie
"""Check raw stream CLI profile routing and refusal before workload admission."""

import asyncio
import json
from argparse import Namespace
from pathlib import Path
from threading import Event
from unittest.mock import AsyncMock, MagicMock, Mock

import pytest

from tachyron.remote.stream import __main__ as cli

_PROFILE = "TACHYRON_STREAM_BROKER_PROFILE"
_SECOND = "TACHYRON_STREAM_SECOND_LISTEN"


@pytest.mark.parametrize(
    ("profile", "second", "clustered"),
    [(None, None, False), ("r3", None, True), (None, "0.0.0.0:5444", False)],
)
def test_dispatch_selects_qualified_profile(
    profile: str | None,
    second: str | None,
    clustered: bool,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    for setting, value in ((_PROFILE, profile), (_SECOND, second)):
        if value is None:
            monkeypatch.delenv(setting, raising=False)
        else:
            monkeypatch.setenv(setting, value)
    secret_path = tmp_path / "fixture"
    args = Namespace(
        mode="consume",
        server="broker",
        user="consumer",
        password_file=secret_path,
        state="state",
        cassandra=["db1"],
    )
    client = MagicMock()
    js, state, ledger, workers = object(), object(), object(), object()
    dial = AsyncMock(return_value=client)
    one, two = AsyncMock(), AsyncMock()
    monkeypatch.setattr(cli, "dial", dial)
    monkeypatch.setattr(cli, "JetStreamContext", Mock(return_value=js))
    monkeypatch.setattr(cli, "own_directory", MagicMock())
    connection = MagicMock()
    connection.return_value.__enter__.return_value = ledger
    monkeypatch.setattr(cli, "connect", connection)
    monkeypatch.setattr(cli.StreamState, "open", Mock(return_value=state))
    monkeypatch.setattr(cli, "_workers", Mock(return_value=workers))
    monkeypatch.setattr(cli, "consume", one)
    monkeypatch.setattr(cli, "consume_two", two)

    stop = Event()
    assert asyncio.run(cli._dispatch(args, stop)) == 0

    dial.assert_awaited_once_with(
        "broker", "consumer", secret_path, clustered=clustered
    )
    if second is None:
        one.assert_awaited_once_with(
            js, state, ledger, workers, stop, clustered=clustered
        )
        two.assert_not_awaited()
    else:
        two.assert_awaited_once_with(js, state, ledger, workers, second, stop)
        one.assert_not_awaited()


def test_cluster_and_second_listener_refused_before_admission(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv(_PROFILE, "r3")
    monkeypatch.setenv(_SECOND, "0.0.0.0:5444")
    dial, own, connect = AsyncMock(), Mock(), Mock()
    monkeypatch.setattr(cli, "dial", dial)
    monkeypatch.setattr(cli, "own_directory", own)
    monkeypatch.setattr(cli, "connect", connect)

    assert asyncio.run(cli._dispatch(Namespace(mode="consume"), Event())) == 1

    assert json.loads(capsys.readouterr().out) == {
        "status": "stopped",
        "detail": "Clustered JetStream supports one processing slot",
    }
    dial.assert_not_awaited()
    own.assert_not_called()
    connect.assert_not_called()
