# Copyright (c) 2026 Hans Valerie
"""Opt-in remote workers and transient or durable batch coordinators."""

import argparse
import json
import os
import platform
import signal
import sys
from contextlib import suppress
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
from time import monotonic
from types import FrameType
from typing import cast
from uuid import UUID

from tachyron.processing import build_manifest

try:
    import grpc

    from tachyron.remote import wire
    from tachyron.remote.coordinator import Batch, listener
    from tachyron.remote.durable import DurableBatch, read_replicated_result
    from tachyron.remote.fenced import (
        FencedLedger,
        Handoff,
        OwnershipError,
        own_fenced_volume,
    )
    from tachyron.remote.ledger import connect
    from tachyron.remote.replica import own_replicated_volume
    from tachyron.remote.storage import IntegrityError, own_volume
    from tachyron.remote.worker import Worker
except ModuleNotFoundError as error:
    if error.name not in ("grpc", "google", "google.protobuf"):
        raise
    if __name__ == "__main__":
        raise SystemExit("Install the optional tachyron[remote] dependencies") from None
    raise


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    modes = parser.add_subparsers(dest="mode", required=True)
    coordinator = modes.add_parser(
        "coordinator", help="Run an ephemeral, one-batch listener"
    )
    coordinator.add_argument("--listen", default="127.0.0.1:5443")
    coordinator.add_argument("--input", type=Path, required=True)
    coordinator.add_argument("--output", type=Path, required=True)
    coordinator.add_argument(
        "--allow",
        type=Path,
        required=True,
        help="JSON map of worker IDs to leaf certificate SHA-256 pins",
    )
    coordinator.add_argument("--width", type=int, default=256)
    coordinator.add_argument("--height", type=int, default=256)
    coordinator.add_argument("--timeout", type=int, default=120)
    durable = modes.add_parser(
        "distributed-coordinator", help="Admit or resume one durable Cassandra batch"
    )
    durable.add_argument("--state", type=Path, required=True)
    durable.add_argument(
        "--result-mirror",
        type=Path,
        default=os.environ.get("TACHYRON_RESULT_MIRROR"),
        help="Private retained mirror for a new raw batch (optional)",
    )
    durable.add_argument("--batch-id", type=UUID, required=True)
    durable.add_argument(
        "--fenced-handoff",
        type=Handoff.parse,
        default=os.environ.get("TACHYRON_FENCED_HANDOFF"),
        help="Opt-in raw batch ownership request PREVIOUS_GENERATION:OPERATION_ID",
    )
    durable.add_argument("--cassandra", action="append", required=True)
    durable.add_argument("--input", type=Path)
    durable.add_argument("--width", type=int)
    durable.add_argument("--height", type=int)
    durable.add_argument("--listen", default="127.0.0.1:5443")
    durable.add_argument("--allow", type=Path, required=True)
    durable.add_argument("--timeout", type=int, default=120)
    durable.add_argument(
        "--capacity-calibration",
        action="store_true",
        help="Report an advisory from separate calibration and evaluation cohorts",
    )
    result = modes.add_parser(
        "replicated-result", help="Export one verified committed raw batch PNG"
    )
    result.add_argument("--state", type=Path, required=True)
    result.add_argument(
        "--result-mirror", type=Path, default=os.environ.get("TACHYRON_RESULT_MIRROR")
    )
    result.add_argument("--batch-id", type=UUID, required=True)
    result.add_argument("--ordinal", type=int, required=True)
    result.add_argument("--cassandra", action="append", required=True)
    worker = modes.add_parser(
        "worker", help="Connect as one contained remote execution slot"
    )
    worker.add_argument("--target", required=True)
    worker.add_argument("--id", required=True)
    stream_worker = modes.add_parser(
        "stream-worker", help="Reconnect across stream events"
    )
    stream_worker.add_argument("--target", required=True)
    stream_worker.add_argument("--id", required=True)
    for mode in (coordinator, durable, worker, stream_worker):
        mode.add_argument("--ca", type=Path, required=True)
        mode.add_argument("--cert", type=Path, required=True)
        mode.add_argument("--key", type=Path, required=True)
    for mode in (coordinator, worker, stream_worker):
        mode.add_argument(
            "--scratch",
            type=Path,
            required=True,
            help="Existing operator-controlled private parent directory",
        )
    return parser


def _pins(path: Path) -> dict[str, str]:
    raw: object = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(raw, dict):
        raise TypeError("Allowlist must be a JSON map")
    pins: dict[str, str] = {}
    for name, digest in cast("dict[object, object]", raw).items():
        if not isinstance(name, str) or not isinstance(digest, str):
            raise TypeError("Worker IDs and pins must be strings")
        pins[name] = digest
    return pins


def main() -> int:
    """Run an explicitly enabled Linux Python 3.13 worker or batch listener."""
    parser = _parser()
    args = parser.parse_args()
    if (
        platform.system() != "Linux"
        or platform.machine() != "x86_64"
        or platform.python_version_tuple()[:2] != ("3", "13")
    ):
        parser.error("Remote execution is supported on Linux x86-64 with Python 3.13")
    return _run(args)


def _serve_batch(
    args: argparse.Namespace,
    batch: Batch,
    credentials: grpc.ServerCredentials,
    stop: Event,
    *,
    quiesce: bool = False,
) -> bool:
    if quiesce and stop.is_set():
        return False
    completed = True
    with listener(batch, args.listen, credentials):
        deadline = monotonic() + args.timeout
        while not batch.done():
            stopped = stop.wait(0.1)
            if quiesce and (
                stopped or (isinstance(batch, DurableBatch) and batch.halted)
            ):
                return False
            if stopped or monotonic() >= deadline:
                batch.cancel()
                completed = False
                break
        stop.wait(0.4)
    return completed


def _emit_calibration(batch: Batch, *, stopped: bool) -> None:
    if not isinstance(batch, DurableBatch):
        return
    report = batch.calibration_report(stopped=stopped)
    if report is None:
        return
    with suppress(OSError):
        sys.stderr.write(json.dumps(report, sort_keys=True) + "\n")


def _coordinate(
    args: argparse.Namespace,
    batch: Batch,
    credentials: grpc.ServerCredentials,
    stop: Event,
) -> int:
    completed = False
    quiesce = args.mode == "distributed-coordinator" and args.fenced_handoff is not None
    try:
        completed = _serve_batch(args, batch, credentials, stop, quiesce=quiesce)
    finally:
        _emit_calibration(batch, stopped=not completed)
    sys.stdout.write(json.dumps(batch.results, sort_keys=True) + "\n")
    if quiesce and not completed:
        return 1
    return (
        0 if all(result[0] == "succeeded" for result in batch.results.values()) else 1
    )


def _run_worker(
    args: argparse.Namespace,
    credentials: grpc.ChannelCredentials,
    stop: Event,
    pipeline: str,
) -> int:
    with TemporaryDirectory(dir=args.scratch, prefix="tachyron-remote-") as scratch:
        with grpc.secure_channel(
            args.target, credentials, options=wire.OPTIONS
        ) as channel:
            worker = Worker(channel, args.id, Path(scratch), pipeline)
            run = worker.run_continuous if args.mode == "stream-worker" else worker.run
            run(stop)
        return 0 if not stop.is_set() else 1


def _export_result(args: argparse.Namespace) -> int:
    if args.result_mirror is None:
        raise ValueError("Select the original result mirror")
    with (
        own_replicated_volume(args.state, args.result_mirror) as volume,
        connect(args.cassandra) as ledger,
    ):
        data = read_replicated_result(
            ledger,
            volume,
            args.batch_id.hex,
            args.ordinal,
            pipeline=wire.configured_pipeline(),
        )
    sys.stdout.buffer.write(data)
    return 0


def _run_durable(
    args: argparse.Namespace,
    pins: dict[str, str],
    credentials: grpc.ServerCredentials,
    stop: Event,
    pipeline: str,
) -> int:
    if (args.width is None) != (args.height is None):
        raise ValueError("Supply both transform dimensions together")
    transform = wire.transform(
        pipeline,
        256 if args.width is None else args.width,
        256 if args.height is None else args.height,
    )
    handoff: Handoff | None = args.fenced_handoff
    if handoff is not None:
        if args.result_mirror is not None or args.capacity_calibration:
            raise OwnershipError(
                "Select fenced ownership without a result mirror or capacity calibration"
            )
        stores = own_fenced_volume(args.state)
    elif args.result_mirror is None:
        stores = own_volume(args.state)
    else:
        stores = own_replicated_volume(args.state, args.result_mirror)

    with stores as volume, connect(args.cassandra) as ledger:
        manifest = (
            build_manifest(args.input)
            if args.input is not None and not volume.sealed
            else None
        )
        explicit = args.width is not None or pipeline != wire.PIPELINE
        config = transform if explicit or manifest is not None else None
        authority = (
            FencedLedger(ledger, volume.root, handoff)
            if handoff is not None
            else ledger
        )
        durable_batch = DurableBatch(
            authority,
            volume,
            args.batch_id.hex,
            manifest,
            config,
            pins,
            capacity_calibration=args.capacity_calibration,
        )
        if isinstance(authority, FencedLedger) and authority.owner is not None:
            owner = authority.owner
            sys.stderr.write(
                json.dumps(
                    {
                        "owner_generation": owner.generation,
                        "operation": owner.operation,
                        "previous_operation": owner.previous_operation,
                        "batch": args.batch_id.hex,
                    },
                    sort_keys=True,
                )
                + "\n"
            )
        return _coordinate(args, durable_batch, credentials, stop)


def _dispatch(args: argparse.Namespace, stop: Event) -> int:
    if args.mode == "replicated-result":
        return _export_result(args)
    pipeline = wire.configured_pipeline()
    ca, cert, key = args.ca.read_bytes(), args.cert.read_bytes(), args.key.read_bytes()
    if args.mode in ("worker", "stream-worker"):
        credentials = grpc.ssl_channel_credentials(ca, key, cert)
        return _run_worker(args, credentials, stop, pipeline)
    if not 1 <= args.timeout <= 3600:
        raise ValueError("Batch timeout must be 1-3600 seconds")
    pins = _pins(args.allow)
    credentials = grpc.ssl_server_credentials(
        [(key, cert)], ca, require_client_auth=True
    )
    if args.mode == "distributed-coordinator":
        return _run_durable(args, pins, credentials, stop, pipeline)
    config = wire.transform(pipeline, args.width, args.height)
    with TemporaryDirectory(dir=args.scratch, prefix="tachyron-remote-") as scratch:
        batch = Batch(
            build_manifest(args.input),
            config,
            Path(scratch),
            args.output,
            pins,
        )
        return _coordinate(args, batch, credentials, stop)


def _run(args: argparse.Namespace) -> int:
    stop = Event()

    def halt(_signum: int, _frame: FrameType | None) -> None:
        stop.set()

    previous = signal.signal(signal.SIGTERM, halt)
    try:
        return _dispatch(args, stop)
    except wire.IndeterminateError:
        sys.stderr.write("Remote RPC or durable ledger outcome is indeterminate\n")
        return 1
    except IntegrityError:
        sys.stderr.write("Durable batch blob missing, unreadable or corrupt\n")
        return 1
    except OwnershipError as error:
        sys.stderr.write(f"{error}\n")
        return 1
    except grpc.RpcError as error:
        status = error.code()
        sys.stderr.write(
            f"Remote RPC rejected ({status.name if status else 'UNKNOWN'})\n"
        )
        return 1
    except (OSError, TypeError, ValueError) as error:
        sys.stderr.write(f"Remote execution stopped ({type(error).__name__})\n")
        return 1
    except KeyboardInterrupt:
        return 130
    finally:
        signal.signal(signal.SIGTERM, previous)


if __name__ == "__main__":
    raise SystemExit(main())
