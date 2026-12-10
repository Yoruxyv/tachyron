# Copyright (c) 2026 Hans Valerie
"""Read or reconstruct bounded distributed application state on a private network."""

import argparse
import asyncio
import json
import re
import sys
from collections.abc import Iterable
from dataclasses import asdict
from hashlib import sha256
from pathlib import Path
from typing import TypedDict, cast

from tachyron.processing.processor import output_filename
from tachyron.remote import wire
from tachyron.remote.durable import _validate_retained_task, verify_terminal_blob
from tachyron.remote.ledger import Ledger, Task, connect
from tachyron.remote.storage import Volume
from tachyron.remote.stream.events import MAX_MESSAGE, STREAM, Event

ROOT = Path("/state")
HOSTS = ("db1", "db2", "db3")
MAX_LOGICAL = 2**20
_ID = re.compile(r"[0-9a-f]{32}")


class BatchRow(TypedDict):
    batch_id: str
    payload: str


class TaskRow(BatchRow):
    shard: int
    ordinal: int


class Logical(TypedDict):
    batches: list[BatchRow]
    tasks: list[TaskRow]


def inventory(ledger: Ledger) -> Logical:
    """Enumerate the stopped workload roster, then serially confirm each row."""
    batch_rows = cast(
        "Iterable[tuple[str]]",
        ledger._execute(
            "SELECT JSON batch_id,payload FROM tachyron_batch.batch_v1 LIMIT 257",
            timeout=12,
        ),
    )
    task_rows = cast(
        "Iterable[tuple[str]]",
        ledger._execute(
            "SELECT JSON batch_id,shard,ordinal,payload FROM tachyron_batch.task_v1 LIMIT 1001",
            timeout=12,
        ),
    )
    batches = sorted(
        (cast("BatchRow", json.loads(row[0])) for row in batch_rows),
        key=lambda row: row["batch_id"],
    )
    tasks = sorted(
        (cast("TaskRow", json.loads(row[0])) for row in task_rows),
        key=lambda row: (row["batch_id"], row["ordinal"]),
    )
    if len(batches) > 256 or len(tasks) > 1000:
        raise ValueError("Distributed recovery roster exceeds its bound")
    for batch in batches:
        confirm_batch(ledger, batch)
    for task in tasks:
        confirm_task(ledger, task)
    return {"batches": batches, "tasks": tasks}


def confirm_batch(ledger: Ledger, batch: BatchRow) -> None:
    if not _ID.fullmatch(batch["batch_id"]) or not wire.DIGEST.fullmatch(
        batch["payload"]
    ):
        raise ValueError("Unsupported distributed workload authority")
    rows = ledger._read(
        "SELECT payload FROM tachyron_batch.batch_v1 WHERE batch_id = %s",
        batch["batch_id"],
    )
    if len(rows) != 1 or rows[0].payload != batch["payload"]:
        raise ValueError("Workload could not be confirmed at serial consistency")


def confirm_task(ledger: Ledger, task: TaskRow) -> None:
    ordinal = task["ordinal"]
    if ordinal not in range(1000) or task["shard"] != ordinal % 16:
        raise ValueError("Task is in an invalid Cassandra partition")
    if ledger.read_task(task["batch_id"], ordinal).encode() != task["payload"]:
        raise ValueError("Task could not be confirmed at serial consistency")


def validate_state(mode: str, logical: Logical) -> None:
    """Qualify a terminal sealed cut and verify each committed file."""
    batches = logical["batches"]
    expected = {row["batch_id"] for row in batches}
    if not batches or (mode == "batch" and len(batches) != 1):
        raise ValueError("Expected at least one fully admitted workload")
    if (
        mode == "stream"
        and {path.name for path in (ROOT / "events").iterdir()} != expected
    ):
        raise ValueError("Stream event state does not match the authoritative roster")
    if mode == "batch" and ROOT.joinpath("events").exists():
        raise ValueError("Unexpected stream state in a batch archive")
    tasks = terminal_roster(logical["tasks"], expected)
    for row in batches:
        identity = row["batch_id"]
        root = ROOT if mode == "batch" else ROOT / "events" / identity
        verify_workload(root, identity, row["payload"], tasks[identity])


def terminal_roster(
    rows: list[TaskRow], expected: set[str]
) -> dict[str, dict[int, Task]]:
    tasks: dict[str, dict[int, Task]] = {batch: {} for batch in expected}
    for row in rows:
        task = Task(**json.loads(row["payload"]))
        _validate_retained_task(task)
        if (
            task.state in {"queued", "active"}
            or row["ordinal"] in tasks[row["batch_id"]]
        ):
            raise ValueError("A task is nonterminal or repeated")
        tasks[row["batch_id"]][row["ordinal"]] = task
    return tasks


def verify_workload(
    root: Path, identity: str, digest: str, tasks: dict[int, Task]
) -> None:
    if not all(
        root.joinpath(name).is_dir() for name in ("inputs", "candidates", "results")
    ):
        raise ValueError("Missing durable workload directories")
    volume = Volume(root)
    if not volume.sealed or not volume.admitted:
        raise ValueError("Incomplete durable workload")
    retained, _, seal = volume.seal(identity, None, None)
    if seal != digest or set(tasks) != set(range(len(retained.entries))):
        raise ValueError("Workload seal or task identities changed")
    visible: set[str] = set()
    for ordinal, entry in enumerate(retained.entries):
        task = tasks[ordinal]
        verify_terminal_blob(volume, ordinal, task, entry)
        if task.state == "succeeded":
            visible.add(output_filename(entry.relative_path))
    volume.audit_results(visible)


def restore(ledger: Ledger, logical: Logical) -> None:
    """Install the exact roster into an independently qualified empty ring."""
    if inventory(ledger) != {"batches": [], "tasks": []}:
        raise ValueError("Destination Cassandra is not empty")
    for batch in logical["batches"]:
        ledger.admit(batch["batch_id"], batch["payload"], resume=False)
    for row in logical["tasks"]:
        ledger.write(
            row["batch_id"], row["ordinal"], None, Task(**json.loads(row["payload"]))
        )


async def broker() -> dict[str, object]:
    """Read a bounded, quiesced single-broker checkpoint."""
    from nats.js import JetStreamContext  # noqa: PLC0415 -- Stream-only dependency.
    from nats.js.errors import NotFoundError  # noqa: PLC0415 -- Not installed in the batch image.

    from tachyron.remote.stream.broker import (  # noqa: PLC0415 -- Stream-only dependencies.
        ALERT_STREAM,
        DEFAULT_SERVER,
        check_profile,
        dial,
    )

    async with await dial(
        DEFAULT_SERVER, "operator", Path("/run/operator-password")
    ) as client:
        js = JetStreamContext(client, timeout=2)
        stream, consumer = await check_profile(js)
        advisory = await js.stream_info(ALERT_STREAM)
        state = stream.state
        if (
            consumer.num_ack_pending
            or state.messages > 256
            or state.last_seq - state.first_seq > 255
        ):
            raise ValueError("JetStream is outside the qualified offline window")
        records: list[dict[str, object]] = []
        for seq in range(max(1, state.first_seq), state.last_seq + 1):
            try:
                item = await js.get_msg(STREAM, seq=seq)
            except NotFoundError:
                continue
            if item.seq != seq or item.subject is None or item.data is None:
                raise ValueError("Broker returned a conflicting record identity")
            event = Event.decode(item.subject, item.data)
            records.append(
                {
                    "seq": seq,
                    "event": event.key,
                    "digest": event.digest,
                    "envelope": sha256(item.data).hexdigest(),
                }
            )
        if len(records) != state.messages:
            raise ValueError("Broker retained inventory changed")
        return {
            "consumer": consumer.name,
            "delivered": asdict(consumer.delivered) if consumer.delivered else None,
            "ack_floor": asdict(consumer.ack_floor) if consumer.ack_floor else None,
            "pending": consumer.num_pending,
            "ack_pending": consumer.num_ack_pending,
            "alerts": {
                "messages": advisory.state.messages,
                "first": advisory.state.first_seq,
                "last": advisory.state.last_seq,
            },
            "first": state.first_seq,
            "last": state.last_seq,
            "records": records,
        }


def payload() -> object:
    data = sys.stdin.buffer.read(MAX_LOGICAL + 1)
    if not 0 < len(data) <= MAX_LOGICAL:
        raise ValueError("Invalid distributed snapshot length")
    return json.loads(data)


def outbox(checkpoint: dict[str, object]) -> dict[str, object]:
    """Verify retained producer bytes and accepted receipts against the broker cut."""
    records = {
        row["seq"]: row
        for row in cast("list[dict[str, object]]", checkpoint["records"])
    }
    events = sorted(ROOT.glob("*.event"))
    receipts = sorted(ROOT.glob("*.receipt"))
    if len(events) > 128 or {path.stem for path in events} != {
        path.stem for path in receipts
    }:
        raise ValueError("Outbox roster is incomplete or exceeds its bound")
    return {path.stem: verify_offer(path, records) for path in events}


def verify_offer(
    path: Path, records: dict[object, dict[str, object]]
) -> dict[str, str]:
    receipt_path = path.with_suffix(".receipt")
    if path.stat().st_size > MAX_MESSAGE or receipt_path.stat().st_size > 1024:
        raise ValueError("Retained producer entry exceeds its bound")
    data = path.read_bytes()
    event = Event.decode("tachyron.ingress.producer1", data)
    receipt = receipt_path.read_bytes()
    value = cast("dict[str, object]", json.loads(receipt))
    status = value["status"]
    if (
        not isinstance(status, str)
        or event.key != path.stem
        or status not in {"accepted", "rejected", "indeterminate"}
    ):
        raise ValueError("Invalid retained producer entry")
    if status == "accepted":
        verify_accepted_offer(event, records.get(value["sequence"]))
    return {
        "event": sha256(data).hexdigest(),
        "receipt": sha256(receipt).hexdigest(),
        "status": status,
    }


def verify_accepted_offer(event: Event, retained: dict[str, object] | None) -> None:
    if (
        retained is None
        or retained["event"] != event.key
        or retained["digest"] != event.digest
    ):
        raise ValueError("Accepted entry lacks a matching retained sequence")


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("mode", choices=("batch", "stream"))
    parser.add_argument("action", choices=("capture", "restore", "broker", "outbox"))
    args = parser.parse_args()
    if args.action in {"broker", "outbox"}:
        result = (
            asyncio.run(broker())
            if args.action == "broker"
            else outbox(cast("dict[str, object]", payload()))
        )
    else:
        with connect(HOSTS) as ledger:
            if args.action == "restore":
                proposed = cast("Logical", payload())
                validate_state(args.mode, proposed)
                restore(ledger, proposed)
            result = inventory(ledger)
            validate_state(args.mode, result)
    sys.stdout.write(json.dumps(result, sort_keys=True, separators=(",", ":")) + "\n")
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except (
        OSError,
        TypeError,
        ValueError,
        KeyError,
        IndexError,
        wire.IndeterminateError,
    ):
        raise SystemExit(1) from None
