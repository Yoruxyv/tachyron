# Copyright (c) 2026 Hans Valerie
"""Reconcile the retained ingress horizon with the paused Cassandra owner."""

from collections import Counter
from collections.abc import Callable, Sequence
from pathlib import Path
from time import monotonic, time

from nats.js import JetStreamContext

from tachyron.processing import ProcessingError
from tachyron.remote import wire
from tachyron.remote.ledger import Ledger
from tachyron.remote.storage import BatchConflictError
from tachyron.remote.stream.broker import MAX_MESSAGES, check_profile, dial
from tachyron.remote.stream.consumer import StreamState, _existing_outcome
from tachyron.remote.stream.events import STREAM, SUBJECT, Event


def _disposition(events: Sequence[Event], state: StreamState, ledger: Ledger) -> str:
    representative = events[0]
    if representative.pipeline != state.pipeline:
        return "conflict"
    admitted = (state.events / representative.key / "admitted").is_file()
    if not admitted:
        return (
            "pending" if ledger.find_task(representative.key, 0) is None else "unknown"
        )
    for event in events:
        try:
            outcome = _existing_outcome(event, state, ledger)
        except BatchConflictError:
            continue
        return "pending" if outcome is None else "terminal"
    return "conflict"


async def _inventory(
    js: JetStreamContext,
    first: int,
    last: int,
    count: int,
    cancelled: Callable[[], bool],
) -> tuple[dict[str, dict[str, Event]], list[tuple[int, str | None, str | None]]]:
    inventory: dict[str, dict[str, Event]] = {}
    scanned: list[tuple[int, str | None, str | None]] = []
    sequence = first
    for _ in range(count):
        if cancelled():
            raise wire.IndeterminateError("Backlog inventory deadline expired")
        item = await js.get_msg(STREAM, seq=sequence, subject=f"{SUBJECT}.*", next=True)
        if item.seq is None or not sequence <= item.seq <= last:
            raise wire.IndeterminateError("Retained broker inventory changed")
        sequence = item.seq + 1
        try:
            event = Event.decode(item.subject or "", item.data or b"")
        except (ValueError, TypeError):
            scanned.append((item.seq, None, None))
            continue
        key, digest = event.key, event.digest
        scanned.append((item.seq, key, digest))
        inventory.setdefault(key, {})[digest] = event
    return inventory, scanned


async def audit_backlog(
    server: str,
    password: Path,
    state: StreamState,
    ledger: Ledger,
    observer_started: float,
    stopped: Callable[[], bool],
) -> dict[str, object]:
    """Count distinct unresolved ingress IDs through an explicit broker watermark.

    The caller holds the paused coordinator's namespace lock. New offers after
    the watermark do not enter this observation. A changed retained horizon,
    missing authority, or deadline yields an explicitly incomplete observation.
    """
    deadline = monotonic() + 30

    def cancelled() -> bool:
        return stopped() or monotonic() >= deadline

    async with await dial(server, "consumer", password) as conn:
        js = JetStreamContext(conn, timeout=2)
        stream, _ = await check_profile(js)
        first = stream.state.first_seq
        last = stream.state.last_seq
        count = stream.state.messages
        if (
            first is None
            or last is None
            or count is None
            or not 0 <= count <= MAX_MESSAGES
        ):
            raise wire.IndeterminateError("Invalid retained broker horizon")
        inventory, scanned = await _inventory(js, first, last, count, cancelled)
        records: dict[str, str] = {}
        for key, variants in inventory.items():
            if cancelled():
                records[key] = "unknown"
                continue
            try:
                records[key] = _disposition(tuple(variants.values()), state, ledger)
            except (ValueError, OSError, wire.IndeterminateError, ProcessingError):
                records[key] = "unknown"
        current, _ = await check_profile(js)
    stable = (first, last, count) == (
        current.state.first_seq,
        current.state.last_seq,
        current.state.messages,
    )
    totals = Counter(records.values())
    complete = stable and not totals["unknown"]
    invalid = sum(row[1] is None for row in scanned)
    return {
        "status": "verified" if complete else "partial",
        "logical_backlog": totals["pending"] if complete else None,
        "known_pending": totals["pending"],
        "unknown": totals["unknown"],
        "conflicts": sum(
            len(variants) > 1 or records[key] == "conflict"
            for key, variants in inventory.items()
        ),
        "invalid_records": invalid,
        "duplicate_records": count - invalid - sum(map(len, inventory.values())),
        "distinct_ids": len(records),
        "broker_records": count,
        "horizon_stable": stable,
        "first_sequence": first,
        "through_sequence": last,
        "observed_at_unix_seconds": time(),
        "observer_elapsed_seconds": monotonic() - observer_started,
        "records": records,
        "inventory": scanned,
        "variant_counts": {key: len(variants) for key, variants in inventory.items()},
    }
