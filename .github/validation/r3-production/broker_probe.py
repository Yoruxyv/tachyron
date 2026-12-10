"""Client-side broker qualification. Stdout contains only sanitized observations."""
import asyncio
import hashlib
import json
import socket
import sys
from uuid import UUID, uuid5
from contextlib import AsyncExitStack
from pathlib import Path

import nats
from nats.errors import Error as NATSError
from nats.js.errors import NotFoundError
from nats.js.api import AckPolicy, ConsumerConfig, DeliverPolicy, DiscardPolicy, RetentionPolicy, StorageType, StreamConfig

STREAM = "TACHYRON_INGRESS_V1"
ALERTS = "TACHYRON_STREAM_ALERTS_V1"
CONSUMER = "tachyron-stream-v1"
FILTER = "tachyron.ingress.*"
SUBJECT = "tachyron.ingress.producer1"
MESSAGE = {1: b"clustered-jetstream-seed", 2: b"clustered-jetstream-confirmation-lost"}
CREDENTIALS = Path("/keys")


def need(condition, code):
    if not condition:
        raise RuntimeError(code)


async def quiet(_error):
    pass


async def dial(role, brokers, *, wrong=False, error_cb=quiet):
    secret = (CREDENTIALS / role).read_text().strip()
    return await nats.connect(
        servers=[f"nats://{broker}:4222" for broker in brokers],
        user=role,
        password="invalid-fixture-password" if wrong else secret,
        inbox_prefix=f"_INBOX.{role}",
        dont_randomize=True,
        allow_reconnect=False,
        max_reconnect_attempts=1,
        connect_timeout=0.45,
        error_cb=error_cb,
    )


def stream_config(name, subject, limit):
    return StreamConfig(
        name=name, subjects=[subject], storage=StorageType.FILE, retention=RetentionPolicy.LIMITS,
        discard=DiscardPolicy.NEW, max_age=0, max_msgs=256, max_msgs_per_subject=-1,
        max_bytes=16 * 1024 * 1024, max_msg_size=limit, duplicate_window=3,
        num_replicas=3, deny_purge=True, allow_rollup_hdrs=False, allow_msg_ttl=False,
    )


def durable_config():
    return ConsumerConfig(
        durable_name=CONSUMER, ack_policy=AckPolicy.EXPLICIT, deliver_policy=DeliverPolicy.ALL,
        filter_subject=FILTER, ack_wait=15, max_ack_pending=16, max_deliver=5, max_waiting=8,
        num_replicas=3, mem_storage=False,
    )


def group(info):
    cfg = info.config
    cluster = info.cluster
    need(cfg.num_replicas == 3 and cluster is not None and cluster.leader, "replication-or-leader")
    members = [replica.name for replica in cluster.replicas or []]
    need(set(members) | {cluster.leader} == {"broker", "broker2", "broker3"}, "replica-roster")
    return {"leader": cluster.leader, "followers": {
        replica.name: {"current": replica.current, "offline": bool(replica.offline)}
        for replica in cluster.replicas or []
    }, "replicas": cfg.num_replicas}


async def snapshot(js):
    stream = await js.stream_info(STREAM)
    alerts = await js.stream_info(ALERTS)
    durable = await js.consumer_info(STREAM, CONSUMER)
    need(stream.config.storage == alerts.config.storage == StorageType.FILE, "file-stream-storage")
    need(durable.config.mem_storage in (False, None), "file-consumer-storage")
    return {
        "ingress": group(stream), "advisories": group(alerts), "consumer": group(durable),
        "messages": stream.state.messages, "first": stream.state.first_seq, "last": stream.state.last_seq,
        "floor": durable.ack_floor.stream_seq, "ack_pending": durable.num_ack_pending,
        "pending": durable.num_pending,
    }


async def retained(js, seq):
    msg = await js.get_msg(STREAM, seq=seq)
    expected = MESSAGE[1 if seq == 1 else 2]
    need(msg.seq == seq and msg.subject == SUBJECT and msg.data == expected, "retained-bytes")
    return hashlib.sha256(msg.data).hexdigest()


async def observe_retained(js, sequence):
    for _ in range(35):
        try:
            return await retained(js, sequence)
        except NotFoundError:
            await asyncio.sleep(0.12)
    raise RuntimeError("unobserved-publish-not-retained")


async def credentials(brokers):
    for broker in brokers:
        for role in ("operator", "producer1", "consumer"):
            async with await dial(role, [broker]) as nc:
                await nc.flush(timeout=1)
            try:
                wrong = await dial(role, [broker], wrong=True)
            except NATSError:
                pass
            else:
                await wrong.close()
                raise RuntimeError("wrong-password-accepted")
        try:
            with socket.create_connection((broker, 6222), timeout=0.4):
                raise RuntimeError("route-port-exposed-on-ingress")
        except OSError:
            pass
    seen = asyncio.Event()
    async def record_denial(error):
        if "permissions violation" in str(error).lower():
            seen.set()
    async with await dial("producer1", brokers, error_cb=record_denial) as producer:
        denied = 0
        for forbidden in ("tachyron.ingress.foreign", f"$JS.API.STREAM.INFO.{STREAM}"):
            seen.clear()
            await producer.publish(forbidden, b"forbidden-synthetic-probe")
            await producer.flush(timeout=1)
            await asyncio.wait_for(seen.wait(), timeout=1)
            denied += 1
    return {"role_broker_pairs": len(brokers) * 3, "wrong_passwords_refused": len(brokers) * 3,
            "ingress_route_ports_refused": len(brokers), "producer_subject_refusals": denied}


async def run(action, brokers):
    if action == "credentials":
        return await credentials(brokers)
    async with AsyncExitStack() as stack:
        if action == "no-quorum":
            nc = await stack.enter_async_context(await dial("producer1", brokers))
            try:
                await nc.jetstream(timeout=1).publish(SUBJECT, b"majority-unavailable", timeout=1)
            except NATSError as error:
                return {"confirmation": "unavailable", "error_class": type(error).__name__}
            raise RuntimeError("publish-confirmed-without-quorum")
        operator = await stack.enter_async_context(await dial("operator", brokers))
        js = operator.jetstream(timeout=1.7)
        if action == "init":
            for name, subject, limit in ((STREAM, FILTER, 1_049_089), (ALERTS,
                    f"$JS.EVENT.ADVISORY.CONSUMER.MAX_DELIVERIES.{STREAM}.{CONSUMER}", 4096)):
                await js.add_stream(config=stream_config(name, subject, limit))
            await js.add_consumer(STREAM, config=durable_config())
        if action in {"seed", "unobserved-publish", "replay"}:
            producer = await stack.enter_async_context(await dial("producer1", brokers))
            if action == "unobserved-publish":
                await producer.publish(SUBJECT, MESSAGE[2], reply="_INBOX.producer1.unobserved",
                                       headers={"Nats-Msg-Id": "qualification-uncertain"})
                await producer.flush(timeout=1)
                return {"confirmation": "deliberately unobserved", "sequence": 2,
                        "sha256": await observe_retained(js, 2)}
            ordinal = 1 if action == "seed" else 3
            ack = await producer.jetstream(timeout=2).publish(SUBJECT, MESSAGE[1 if ordinal == 1 else 2], stream=STREAM)
            need(ack.seq == ordinal and ack.stream == STREAM and not ack.duplicate, "wrong-puback")
            return {"sequence": ack.seq, "sha256": await retained(js, ordinal)}
        if action in {"unobserved-ack", "ack-after-recovery"}:
            nc = await stack.enter_async_context(await dial("consumer", brokers))
            sub = await nc.jetstream(timeout=2).pull_subscribe_bind(consumer=CONSUMER, stream=STREAM,
                  pending_msgs_limit=2, pending_bytes_limit=4_194_304)
            if action == "unobserved-ack":
                first, = await sub.fetch(1, timeout=3)
                need(first.metadata.sequence.stream == 1, "first-delivery-sequence")
                await first.ack_sync(timeout=2)
                second, = await sub.fetch(1, timeout=3)
                need(second.metadata.sequence.stream == 2, "second-delivery-sequence")
                await nc.publish(second.reply, b"+ACK", reply="_INBOX.consumer.unobserved")
                await nc.flush(timeout=1)
                return {"sequence": 2, "confirmation": "deliberately unobserved"}
            third, = await sub.fetch(1, timeout=3)
            need(third.metadata.sequence.stream == 3, "replay-delivery-sequence")
            await third.ack_sync(timeout=2)
            return {"sequence": 3}
        state = await snapshot(js)
        if action == "application-status":
            assert 0 <= state["last"] <= 4
            records = {}
            namespace = UUID("8fd71743-4ed2-4d37-99c1-82d93af5b835")
            for sequence in range(1, state["last"] + 1):
                msg = await js.get_msg(STREAM, seq=sequence)
                need(msg.seq == sequence and msg.subject == SUBJECT, "unexpected-application-sequence")
                header, marker, image = msg.data.partition(b"\n")
                need(marker and len(header) <= 512, "invalid-application-envelope")
                values = json.loads(header)
                need(values["version"] == 1 and values["pipeline"] == "resize-grayscale-v1",
                     "different-application-envelope-version")
                identifier = uuid5(namespace, f"producer1/{values['event_id']}/{values['generation']}/{values['pipeline']}").hex
                checksum = hashlib.sha256(image).hexdigest()
                need(checksum == values["digest"], "application-envelope-image-digest")
                records[str(sequence)] = {"event": identifier, "image": checksum,
                                          "encoded": hashlib.sha256(msg.data).hexdigest()}
            return {**state, "records": records}
        state["retained_sha256"] = {str(seq): await retained(js, seq) for seq in range(1, min(state["last"], 3) + 1)}
        return state


if __name__ == "__main__":
    try:
        output = asyncio.run(run(sys.argv[1], sys.argv[2:]))
    except (NATSError, OSError, ValueError, RuntimeError) as error:
        code = str(error) if type(error) is RuntimeError else type(error).__name__
        print(json.dumps({"failure": code}))
        raise SystemExit(1) from None
    print(json.dumps(output, sort_keys=True))
