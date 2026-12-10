# Copyright (c) 2026 Hans Valerie
"""Exercise the opt-in stream scheduler without weakening the stock broker."""

import asyncio
from collections import deque
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from functools import partial
from pathlib import Path
from threading import Barrier
from threading import Event as StopEvent
from types import SimpleNamespace
from typing import cast
from unittest.mock import AsyncMock
from uuid import UUID

import grpc
import pytest
from nats.aio.msg import Msg
from nats.errors import TimeoutError as NATSTimeout
from nats.js import JetStreamContext

from tachyron.remote.ledger import Ledger, Task
from tachyron.remote.stream import consumer, parallel
from tachyron.remote.stream.consumer import EventCapacityError, StreamState, Workers
from tachyron.remote.stream.events import Event


def event(identity: int, payload: bytes = b"image") -> Event:
    return Event("producer", UUID(int=identity).hex, 0, payload)


def message(sequence: int, item: Event) -> Msg:
    return cast(
        "Msg",
        SimpleNamespace(
            subject=item.subject,
            data=item.encode(),
            metadata=SimpleNamespace(sequence=SimpleNamespace(stream=sequence)),
            ack_sync=AsyncMock(),
            nak=AsyncMock(),
            in_progress=AsyncMock(),
        ),
    )


class Fixture:
    """Hold a bounded pull fixture and the same configured worker identities."""

    def __init__(self, root: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        self.pending: deque[Msg] = deque()
        self.pulls = 0
        self.stop = StopEvent()
        self.source = StreamState.open(root)
        self.workers = Workers(
            "127.0.0.1:5443",
            cast("grpc.ServerCredentials", None),
            {"worker1": "a" * 64, "worker2": "b" * 64},
        )
        self.ledger = cast("Ledger", SimpleNamespace())
        self.broker = cast(
            "JetStreamContext",
            SimpleNamespace(
                pull_subscribe_bind=AsyncMock(
                    return_value=SimpleNamespace(fetch=self.fetch)
                )
            ),
        )
        monkeypatch.setattr(parallel, "check_profile", AsyncMock())
        monkeypatch.setattr(parallel, "_PROGRESS_SECONDS", 0.005)

    async def fetch(self, batch: int, **options: float) -> list[Msg]:
        assert batch == 1
        assert options == {"timeout": 1}
        await asyncio.sleep(0.001)
        if not self.pending:
            raise NATSTimeout
        self.pulls += 1
        return [self.pending.popleft()]

    async def run(self) -> None:
        await parallel.consume_two(
            self.broker,
            self.source,
            self.ledger,
            self.workers,
            "127.0.0.1:5444",
            self.stop,
        )


async def wait(predicate: Callable[[], bool]) -> None:
    for _ in range(500):
        if predicate():
            return
        await asyncio.sleep(0.002)
    raise TimeoutError("Fixture state did not settle")


def test_two_slots_overlap_and_ack_independently(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def scenario() -> None:
        fixture = Fixture(tmp_path, monkeypatch)
        items = [event(i) for i in (1, 2, 3)]
        messages = [message(i + 1, item) for i, item in enumerate(items)]
        fixture.pending.extend(messages)
        gates = {item.key: asyncio.Event() for item in items}
        running: dict[str, tuple[Path, Workers]] = {}
        acks: list[int] = []

        async def settle(
            msg: Msg,
            item: Event,
            state: StreamState,
            _ledger: Ledger,
            workers: Workers,
            _stop: StopEvent,
            _obs: object,
        ) -> Task:
            running[item.key] = (state.sources, workers)
            await gates[item.key].wait()
            return Task(state="succeeded", digest="a" * 64)

        def ack(number: int, *, timeout: float) -> None:
            assert timeout == 2
            acks.append(number)
            if number == 1:
                fixture.stop.set()

        monkeypatch.setattr(consumer, "_settle_delivery", settle)
        for i, msg in enumerate(messages, 1):
            msg.ack_sync = AsyncMock(side_effect=partial(ack, i))

        job = asyncio.create_task(fixture.run())
        await wait(lambda: len(running) == 2)
        assert fixture.pulls == 2
        first, second = (running[item.key] for item in items[:2])
        assert first[0] != second[0]
        assert first[1].pins == {"worker1": "a" * 64}
        assert second[1].pins == {"worker2": "b" * 64}
        assert first[1].rpc_limit == second[1].rpc_limit == 12
        gates[items[1].key].set()
        await wait(lambda: len(running) == 3)
        assert acks == [2]
        gates[items[2].key].set()
        await wait(lambda: acks == [2, 3])
        gates[items[0].key].set()
        await asyncio.wait_for(job, 4)
        assert acks == [2, 3, 1]

    asyncio.run(scenario())


@pytest.mark.parametrize(
    ("conflict", "has_authority"), [(False, True), (False, False), (True, False)]
)
def test_duplicate_requires_its_own_terminal_verification(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, conflict: bool, has_authority: bool
) -> None:
    async def scenario() -> None:
        fixture = Fixture(tmp_path, monkeypatch)
        item = event(1)
        duplicate = event(1, b"changed") if conflict else event(1)
        primary, matched = message(1, item), message(2, duplicate)
        fixture.pending.extend((primary, matched))
        leader = asyncio.Event()
        verified: list[Event] = []
        terminal = Task(state="succeeded", digest="a" * 64)

        async def settle(*_args: object) -> Task:
            await leader.wait()
            return terminal

        def read(item: Event, _state: StreamState, _ledger: Ledger) -> Task | None:
            verified.append(item)
            return terminal if has_authority else None

        monkeypatch.setattr(consumer, "_settle_delivery", settle)
        monkeypatch.setattr(parallel, "_existing_outcome", read)
        ack = cast("AsyncMock", matched.ack_sync)
        nak = cast("AsyncMock", matched.nak)
        progress = cast("AsyncMock", matched.in_progress)
        job = asyncio.create_task(fixture.run())
        await wait(
            lambda: nak.await_count > 0 if conflict else progress.await_count > 0
        )
        assert not verified
        ack.assert_not_awaited()
        leader.set()
        await wait(lambda: bool(ack.await_count or nak.await_count))
        await wait(lambda: cast("AsyncMock", primary.ack_sync).await_count == 1)
        fixture.stop.set()
        await asyncio.wait_for(job, 4)
        assert verified == ([] if conflict else [duplicate])
        if has_authority:
            ack.assert_awaited_once_with(timeout=2)
        else:
            nak.assert_awaited_once_with(delay=2)
            ack.assert_not_awaited()

    asyncio.run(scenario())


def test_cancel_joins_live_jobs_before_releasing_owner(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def scenario() -> None:
        fixture = Fixture(tmp_path, monkeypatch)
        messages = [message(i, event(i)) for i in (1, 2)]
        fixture.pending.extend(messages)
        started = [StopEvent(), StopEvent()]
        release = StopEvent()

        def process(item: Event, *_args: object) -> Task:
            started[int(UUID(hex=item.event_id)) - 1].set()
            assert release.wait(4)
            return Task(state="succeeded", digest="a" * 64)

        monkeypatch.setattr(consumer, "_process", process)
        job = asyncio.create_task(fixture.run())
        try:
            await wait(lambda: all(flag.is_set() for flag in started))
            job.cancel()
            await wait(fixture.stop.is_set)
            job.cancel()
            await asyncio.sleep(0)
            assert not job.done()
        finally:
            release.set()
        with pytest.raises(asyncio.CancelledError):
            await asyncio.wait_for(job, 4)
        for msg in messages:
            cast("AsyncMock", msg.ack_sync).assert_not_awaited()

    asyncio.run(scenario())


def test_slot_staging_and_last_reservation_are_isolated(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    state = StreamState.open(tmp_path)
    other_source = state.sources / "worker2"
    alternate = replace(state, sources=other_source)
    monkeypatch.setattr(consumer, "MAX_EVENTS", 1)
    barrier = Barrier(2)

    def attempt(source: StreamState, number: int) -> bool:
        barrier.wait(timeout=4)
        try:
            source.admit(event(number))
        except EventCapacityError:
            return False
        return True

    with ThreadPoolExecutor(max_workers=2) as pool:
        jobs = [
            pool.submit(attempt, source, i)
            for i, source in enumerate((state, alternate))
        ]
        results = [job.result(timeout=4) for job in jobs]
    assert sum(results) == 1
    assert len(list(state.events.iterdir())) == 1
    assert (
        state.manifest(event(1), stage=False).root
        != alternate.manifest(event(1), stage=False).root
    )
    assert (
        state.manifest(event(1), stage=False).sha256
        == alternate.manifest(event(1), stage=False).sha256
    )
