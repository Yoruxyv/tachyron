# Copyright (c) 2026 Hans Valerie
"""Bounded JetStream profile and producer acceptance reconciliation."""

import json
from collections.abc import Callable
from dataclasses import asdict
from pathlib import Path
from typing import Protocol, TypedDict, cast
from urllib.parse import urlsplit

from nats.aio.client import Client
from nats.errors import Error as NATSError
from nats.js import JetStreamContext
from nats.js.api import (
    AckPolicy,
    ClusterInfo,
    ConsumerConfig,
    ConsumerInfo,
    DeliverPolicy,
    DiscardPolicy,
    RetentionPolicy,
    StorageType,
    StreamConfig,
    StreamInfo,
)
from nats.js.errors import APIError, NotFoundError

from tachyron.remote.storage import durable_write
from tachyron.remote.stream.events import (
    CONSUMER,
    MAX_MESSAGE,
    STREAM,
    SUBJECT,
    TOKEN,
    Event,
    Receipt,
    Status,
)

MAX_MESSAGES = 256
MAX_BYTES = 16 * 1024 * 1024
MAX_PENDING = 16
MAX_DELIVERIES = 5
ACK_WAIT = 15
DEDUPE = 3
ALERT_STREAM = "TACHYRON_STREAM_ALERTS_V1"
DEFAULT_SERVER = "nats://broker:4222"
CLUSTER_NAME = "tachyron-local-r3"
CLUSTER_BROKERS = ("broker", "broker2", "broker3")
_ALERT_SUBJECT = f"$JS.EVENT.ADVISORY.CONSUMER.MAX_DELIVERIES.{STREAM}.{CONSUMER}"
_FILTER = f"{SUBJECT}.*"
_CAPACITY_ERRORS = frozenset(("maximum messages exceeded", "maximum bytes exceeded"))
CAPACITY_REFUSAL = "Stream capacity reached"
_UNCONFIRMED = Receipt("indeterminate", "Broker acceptance could not be confirmed")


class _Provisioner(Protocol):
    async def add_stream(self, *, config: StreamConfig) -> StreamInfo: ...

    async def add_consumer(
        self, stream: str, *, config: ConsumerConfig
    ) -> ConsumerInfo: ...


class _ReceiptFields(TypedDict):
    status: Status
    detail: str
    sequence: int | None


async def dial(
    server: str, user: str, password_file: Path, *, clustered: bool = False
) -> Client:
    """Connect with scoped credentials and bounded connection setup."""
    if clustered and server != DEFAULT_SERVER:
        raise ValueError("Clustered JetStream requires the fixed broker roster")
    url = urlsplit(server)
    if (
        url.scheme not in ("nats", "tls")
        or not url.hostname
        or url.username is not None
        or url.path
        or url.query
        or url.fragment
        or not TOKEN.fullmatch(user)
    ):
        raise ValueError("Invalid broker address or account")
    with password_file.open("rb") as secret:
        password = secret.read(1025).rstrip(b"\r\n")
    if not 1 <= len(password) <= 1024:
        raise ValueError("Invalid broker password file")
    client = Client()
    await client.connect(
        [f"nats://{name}:4222" for name in CLUSTER_BROKERS] if clustered else server,
        user=user,
        password=password.decode("utf-8"),
        inbox_prefix=f"_INBOX.{user}",
        allow_reconnect=False,
        # nats-py treats zero as unlimited during the initial connection.
        max_reconnect_attempts=1,
        connect_timeout=2,
        dont_randomize=clustered,
    )
    return client


def _stream_config(
    name: str, subject: str, *, limit: int = MAX_MESSAGE, clustered: bool = False
) -> StreamConfig:
    return StreamConfig(
        name=name,
        subjects=[subject],
        storage=StorageType.FILE,
        retention=RetentionPolicy.LIMITS,
        discard=DiscardPolicy.NEW,
        max_age=0,
        max_msgs=MAX_MESSAGES,
        max_msgs_per_subject=-1,
        max_bytes=MAX_BYTES,
        max_msg_size=limit,
        duplicate_window=DEDUPE,
        num_replicas=3 if clustered else 1,
        deny_purge=True,
        allow_rollup_hdrs=False,
        allow_msg_ttl=False,
    )


def _check_stream(info: StreamInfo, expected: StreamConfig) -> None:
    actual = info.config.as_dict()
    if any(actual.get(key) != value for key, value in expected.as_dict().items()):
        raise ValueError(
            "Broker stream configuration differs from the supported profile"
        )
    if expected.num_replicas == 3:
        if any(
            actual.get(key) for key in ("mirror", "sources", "sealed", "allow_direct")
        ):
            raise ValueError("Unexpected clustered stream policy")
        _check_group(info.cluster)


def _check_group(cluster: ClusterInfo | None) -> None:
    if cluster is None or cluster.name != CLUSTER_NAME or not cluster.leader:
        raise ValueError("JetStream cluster authority could not be verified")
    names: list[str | None] = [
        cluster.leader,
        *(peer.name for peer in cluster.replicas or ()),
    ]
    if len(names) != len(CLUSTER_BROKERS) or set(names) != set(CLUSTER_BROKERS):
        raise ValueError("JetStream replica roster differs from the supported profile")


def _consumer_config(*, clustered: bool = False) -> ConsumerConfig:
    return ConsumerConfig(
        durable_name=CONSUMER,
        ack_policy=AckPolicy.EXPLICIT,
        deliver_policy=DeliverPolicy.ALL,
        filter_subject=_FILTER,
        ack_wait=ACK_WAIT,
        max_ack_pending=MAX_PENDING,
        max_deliver=MAX_DELIVERIES,
        max_waiting=8,
        num_replicas=3 if clustered else None,
    )


def _check_consumer(consumer: ConsumerInfo, *, clustered: bool) -> None:
    actual = consumer.config.as_dict()
    expected = _consumer_config(clustered=clustered).as_dict()
    if any(actual.get(key) != val for key, val in expected.items()):
        raise ValueError(
            "Broker consumer configuration differs from the supported profile"
        )
    if clustered:
        if any(
            actual.get(key)
            for key in (
                "mem_storage",
                "deliver_subject",
                "filter_subjects",
                "backoff",
                "inactive_threshold",
                "headers_only",
                "rate_limit_bps",
                "pause_until",
            )
        ):
            raise ValueError("Unexpected clustered durable consumer policy")
        _check_group(consumer.cluster)


def _stream_configs(*, clustered: bool) -> tuple[StreamConfig, StreamConfig]:
    return (
        _stream_config(STREAM, _FILTER, clustered=clustered),
        _stream_config(ALERT_STREAM, _ALERT_SUBJECT, limit=4096, clustered=clustered),
    )


async def check_profile(
    js: JetStreamContext, *, clustered: bool = False
) -> tuple[StreamInfo, ConsumerInfo]:
    """Reject unsafe retention, acknowledgement, or delivery changes."""
    ingress, advisory = _stream_configs(clustered=clustered)
    stream = await js.stream_info(STREAM)
    _check_stream(stream, ingress)
    if clustered:
        _check_stream(await js.stream_info(ALERT_STREAM), advisory)
    consumer: ConsumerInfo = await js.consumer_info(STREAM, CONSUMER)
    _check_consumer(consumer, clustered=clustered)
    return stream, consumer


async def _initialize_cluster(js: JetStreamContext) -> None:
    """Validate all retained policy before sending any create-only requests."""
    missing: list[StreamConfig] = []
    for name, config in zip(
        (STREAM, ALERT_STREAM), _stream_configs(clustered=True), strict=True
    ):
        try:
            existing = await js.stream_info(name)
        except NotFoundError:
            missing.append(config)
        else:
            _check_stream(existing, config)
    try:
        consumer = await js.consumer_info(STREAM, CONSUMER)
    except NotFoundError:
        consumer = None
    if consumer is not None:
        _check_consumer(consumer, clustered=True)
    provisioner = cast("_Provisioner", js)
    for config in missing:
        _check_stream(await provisioner.add_stream(config=config), config)
    if consumer is None:
        # nats-py 2.16's add_consumer is an upsert. The create action refuses
        # differently configured consumers even if one appeared after the read.
        config = _consumer_config(clustered=True)
        await js._api_request(
            f"$JS.API.CONSUMER.CREATE.{STREAM}.{CONSUMER}.{_FILTER}",
            json.dumps(
                {"stream_name": STREAM, "config": config.as_dict(), "action": "create"}
            ).encode(),
        )
    await check_profile(js, clustered=True)


async def initialize(js: JetStreamContext, *, clustered: bool = False) -> None:
    """Create missing streams and durable pull consumer without rewriting existing policy."""
    if clustered:
        await _initialize_cluster(js)
        return
    provisioner = cast("_Provisioner", js)
    for name, config in (
        (STREAM, _stream_config(STREAM, _FILTER)),
        (ALERT_STREAM, _stream_config(ALERT_STREAM, _ALERT_SUBJECT, limit=4096)),
    ):
        try:
            existing = await js.stream_info(name)
        except NotFoundError:
            existing = await provisioner.add_stream(config=config)
        _check_stream(existing, config)
    try:
        await js.consumer_info(STREAM, CONSUMER)
    except NotFoundError:
        await provisioner.add_consumer(STREAM, config=_consumer_config())
    await check_profile(js)


def _prior(path: Path) -> Receipt | None:
    if not path.exists():
        return None
    with path.open("rb") as stream:
        data = stream.read(1025)
    receipt = Receipt(**cast("_ReceiptFields", json.loads(data)))
    if receipt.status not in ("accepted", "rejected", "indeterminate"):
        raise ValueError("Invalid producer receipt")
    return receipt


def _refusal(error: APIError, *, uncertain: bool) -> Receipt | None:
    if error.err_code == 10077 and error.description in _CAPACITY_ERRORS:
        detail = CAPACITY_REFUSAL
    elif error.err_code in (10054, 10060):
        detail = "Broker refused this offer"
    else:
        return None
    return _UNCONFIRMED if uncertain else Receipt("rejected", detail)


async def _offer(
    js: JetStreamContext,
    subject: str,
    payload: bytes,
    headers: dict[str, str],
    *,
    uncertain: bool,
) -> Receipt | None:
    """Return a final receipt or leave the offer eligible for another attempt."""
    try:
        ack = await js.publish(
            subject, payload, timeout=1, stream=STREAM, headers=headers.copy()
        )
    except APIError as error:
        return _refusal(error, uncertain=uncertain)
    except (OSError, NATSError):
        return None
    if ack.stream != STREAM or ack.seq <= 0:
        return _UNCONFIRMED
    if not ack.duplicate:
        return Receipt("accepted", "Broker accepted ingress", ack.seq)
    # A stream-wide duplicate does not confirm this offer. Retry without the ID.
    headers.clear()
    return None


async def _submit(js: JetStreamContext, event: Event, uncertain: bool) -> Receipt:
    subject, payload = event.subject, event.encode()
    headers = {"Nats-Msg-Id": event.transport_id}
    for _ in range(3):
        receipt = await _offer(js, subject, payload, headers, uncertain=uncertain)
        if receipt is not None:
            return receipt
        uncertain = True
    return _UNCONFIRMED


async def publish(
    js: JetStreamContext,
    root: Path,
    event: Event,
    *,
    replay: bool,
    on_accept: Callable[[str], None] | None = None,
) -> Receipt:
    """Persist attempt intent and preserve uncertainty until a valid PubAck arrives."""
    path = root / f"{event.key}.receipt"
    prior = _prior(path)
    if prior is not None and prior.status == "accepted" and not replay:
        return prior
    unknown = prior is not None and prior.status == "indeterminate"
    # Preserve a confirmed original receipt even if an explicit replay fails.
    preserve = prior is not None and prior.status == "accepted"
    if not preserve:
        durable_write(
            path, json.dumps(asdict(Receipt("indeterminate", "Offer pending"))).encode()
        )
    result = await _submit(js, event, unknown)
    if not preserve or result.status == "accepted":
        durable_write(path, json.dumps(asdict(result)).encode())
    if result.status == "accepted" and not preserve and on_accept is not None:
        on_accept(event.key)
    return result
