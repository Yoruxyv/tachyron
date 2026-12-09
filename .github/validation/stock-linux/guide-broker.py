"""Read a paused stock guide's JetStream inventory directly, without the dashboard."""

import asyncio
import json
import sys
from pathlib import Path

from nats.js import JetStreamContext

from tachyron.distributed.runtime import PreviewConfig
from tachyron.remote.stream.broker import CONSUMER, MAX_MESSAGES, dial
from tachyron.remote.stream.events import STREAM, SUBJECT, Event


def horizon(info):
    return info.state.first_seq, info.state.last_seq, info.state.messages


async def read_paused():
    config = PreviewConfig.model_validate_json(
        Path("/run/distributed.json").read_bytes()
    )
    if config.mode != "stream" or config.broker is None:
        raise ValueError("stream-required")
    broker = config.broker
    async with await dial(broker.server, "consumer", broker.consumer_password) as conn:
        jetstream = JetStreamContext(conn, timeout=2)
        before = await jetstream.stream_info(STREAM)
        consumer = await jetstream.consumer_info(STREAM, CONSUMER)
        first, last, count = horizon(before)
        if first is None or last is None or count is None or not 0 <= count <= MAX_MESSAGES:
            raise ValueError("horizon")
        inventory = []
        next_sequence = first
        for _ in range(count):
            item = await jetstream.get_msg(
                STREAM, seq=next_sequence, subject=f"{SUBJECT}.*", next=True
            )
            if item.seq is None or not next_sequence <= item.seq <= last:
                raise ValueError("sequence")
            event = Event.decode(item.subject or "", item.data or b"")
            inventory.append([item.seq, event.key, event.digest])
            next_sequence = item.seq + 1
        after = await jetstream.stream_info(STREAM)
        if horizon(after) != (first, last, count):
            raise ValueError("changed-horizon")
        return {
            "source": "direct_jetstream_consumer_reads",
            "first_sequence": first,
            "through_sequence": last,
            "broker_records": count,
            "inventory": inventory,
            "pending_deliveries": consumer.num_pending,
            "ack_pending_deliveries": consumer.num_ack_pending,
            "ack_floor": None if consumer.ack_floor is None else consumer.ack_floor.stream_seq,
        }


if __name__ == "__main__":
    try:
        snapshot = asyncio.run(asyncio.wait_for(read_paused(), timeout=30))
    except Exception:
        sys.stderr.write("Direct read-only broker capture failed.\n")
        sys.exit(1)
    print(json.dumps(snapshot, sort_keys=True))
