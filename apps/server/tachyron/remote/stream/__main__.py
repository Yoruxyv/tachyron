# Copyright (c) 2026 Hans Valerie
"""Operator CLI for the opt-in durable JetStream workload."""

import argparse
import asyncio
import os
import platform
import signal
from dataclasses import asdict
from pathlib import Path
from threading import Event
from types import FrameType
from uuid import UUID

import grpc
from nats.errors import Error as NATSError
from nats.js import JetStreamContext

from tachyron.remote import wire
from tachyron.remote.__main__ import _pins
from tachyron.remote.ledger import connect
from tachyron.remote.storage import own_directory
from tachyron.remote.stream.broker import DEFAULT_SERVER, dial, initialize, publish
from tachyron.remote.stream.consumer import (
    StreamState,
    Workers,
    consume,
    emit,
    reconcile,
    status,
)
from tachyron.remote.stream.events import stage
from tachyron.remote.stream.parallel import consume_two


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--server", default=DEFAULT_SERVER)
    parser.add_argument("--user", required=True)
    parser.add_argument("--password-file", required=True, type=Path)
    modes = parser.add_subparsers(dest="mode", required=True)
    modes.add_parser(
        "init", help="Create the broker stream, consumer and advisory stream"
    )
    modes.add_parser("status", help="Report retained, pending and exhausted deliveries")
    producer = modes.add_parser(
        "publish", help="Stage or retry a single immutable event"
    )
    producer.add_argument("--outbox", required=True, type=Path)
    producer.add_argument("--event-id", required=True, type=UUID)
    producer.add_argument("--generation", type=int, default=0)
    producer.add_argument("--image", type=Path)
    producer.add_argument(
        "--replay", action="store_true", help="Offer an already accepted event again"
    )
    consumer = modes.add_parser(
        "consume", help="Process the private durable pull stream"
    )
    consumer.add_argument("--listen", default="127.0.0.1:5443")
    consumer.add_argument("--timeout", type=int, default=330)
    for flag in ("allow", "ca", "cert", "key"):
        consumer.add_argument(f"--{flag}", type=Path, required=True)
    inspect = modes.add_parser(
        "inspect", help="Reconcile a range of up to 64 retained sequences"
    )
    prune = modes.add_parser(
        "prune", help="Remove a verified terminal checkpoint below the ACK floor"
    )
    for mode in (consumer, inspect, prune):
        mode.add_argument("--state", type=Path, required=True)
        mode.add_argument("--cassandra", action="append", required=True)
    for mode in (inspect, prune):
        mode.add_argument("--start", type=int, required=True)
        mode.add_argument("--through", type=int, required=True)
    return parser


def _workers(args: argparse.Namespace) -> Workers:
    if not 1 <= args.timeout <= 3600:
        raise ValueError("Worker timeout must be 1-3600 seconds")
    credentials = grpc.ssl_server_credentials(
        [(args.key.read_bytes(), args.cert.read_bytes())],
        args.ca.read_bytes(),
        require_client_auth=True,
    )
    return Workers(args.listen, credentials, _pins(args.allow), args.timeout)


async def _publish(args: argparse.Namespace, pipeline: str, *, clustered: bool) -> int:
    with own_directory(args.outbox) as outbox:
        event = stage(
            outbox, args.user, args.event_id, args.generation, args.image, pipeline
        )
        async with await dial(
            args.server, args.user, args.password_file, clustered=clustered
        ) as nc:
            receipt = await publish(
                JetStreamContext(nc, timeout=2), outbox, event, replay=args.replay
            )
        emit(dict(event=event.key, digest=event.digest, **asdict(receipt)))
        return 0 if receipt.status == "accepted" else 1


async def _dispatch(args: argparse.Namespace, stop: Event) -> int:
    pipeline = wire.configured_pipeline()
    profile = os.environ.get("TACHYRON_STREAM_BROKER_PROFILE", "single")
    if profile not in {"single", "r3"}:
        raise ValueError("Unsupported JetStream profile")
    clustered = profile == "r3"
    second = os.environ.get("TACHYRON_STREAM_SECOND_LISTEN")
    if args.mode == "consume" and clustered and second is not None:
        emit(
            {
                "status": "stopped",
                "detail": "Clustered JetStream supports one processing slot",
            }
        )
        return 1
    if args.mode == "publish":
        return await _publish(args, pipeline, clustered=clustered)
    async with await dial(
        args.server, args.user, args.password_file, clustered=clustered
    ) as nc:
        js = JetStreamContext(nc, timeout=2)
        if args.mode == "init":
            await initialize(js, clustered=clustered)
        elif args.mode == "status":
            await status(js, clustered=clustered)
        else:
            with own_directory(args.state) as root, connect(args.cassandra) as ledger:
                state = StreamState.open(root, pipeline)
                if args.mode == "consume" and second is not None:
                    await consume_two(js, state, ledger, _workers(args), second, stop)
                elif args.mode == "consume":
                    await consume(
                        js, state, ledger, _workers(args), stop, clustered=clustered
                    )
                else:
                    await reconcile(
                        js,
                        state,
                        ledger,
                        args.start,
                        args.through,
                        prune=args.mode == "prune",
                        clustered=clustered,
                    )
    return 0


def main() -> int:
    """Run a bounded operation on the supported preview runtime."""
    parser = _parser()
    args = parser.parse_args()
    if (
        platform.system() != "Linux"
        or platform.machine() != "x86_64"
        or platform.python_version_tuple()[:2] != ("3", "13")
    ):
        parser.error("Stream processing requires Linux x86-64 with Python 3.13")
    stop = Event()

    def halt(_signal: int, _frame: FrameType | None) -> None:
        stop.set()

    previous = signal.signal(signal.SIGTERM, halt)
    try:
        return asyncio.run(_dispatch(args, stop))
    except (NATSError, wire.IndeterminateError):
        emit(
            {
                "status": "indeterminate",
                "detail": "Broker or ledger outcome is unconfirmed",
            }
        )
        return 1
    except (OSError, ValueError):
        emit(
            {
                "status": "stopped",
                "detail": "Invalid configuration, event, or local state",
            }
        )
        return 1
    except KeyboardInterrupt:
        return 130
    finally:
        signal.signal(signal.SIGTERM, previous)


if __name__ == "__main__":
    raise SystemExit(main())
