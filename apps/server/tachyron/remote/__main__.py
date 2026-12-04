# Copyright (c) 2026 Hans Valerie
"""Explicit opt-in entry point for the bounded D2 transport."""

import argparse
import json
import platform
import signal
import sys
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
from time import monotonic
from types import FrameType
from typing import cast

from tachyron.processing import TransformConfig, build_manifest

try:
    import grpc

    from tachyron.remote import wire
    from tachyron.remote.coordinator import Batch, listener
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
    worker = modes.add_parser(
        "worker", help="Connect as one contained remote execution slot"
    )
    worker.add_argument("--target", required=True)
    worker.add_argument("--id", required=True)
    for mode in (coordinator, worker):
        mode.add_argument("--ca", type=Path, required=True)
        mode.add_argument("--cert", type=Path, required=True)
        mode.add_argument("--key", type=Path, required=True)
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
    """Run an explicitly enabled Linux Python 3.13 worker or D2 batch listener."""
    parser = _parser()
    args = parser.parse_args()
    if (
        platform.system() != "Linux"
        or platform.machine() != "x86_64"
        or platform.python_version_tuple()[:2] != ("3", "13")
    ):
        parser.error("Remote execution is supported on Linux x86-64 with Python 3.13")
    return _run(args)


def _run(args: argparse.Namespace) -> int:
    stop = Event()

    def halt(_signum: int, _frame: FrameType | None) -> None:
        stop.set()

    with TemporaryDirectory(dir=args.scratch, prefix="tachyron-remote-") as scratch:
        previous = signal.signal(signal.SIGTERM, halt)
        try:
            ca, cert, key = (
                args.ca.read_bytes(),
                args.cert.read_bytes(),
                args.key.read_bytes(),
            )
            if args.mode == "worker":
                credentials = grpc.ssl_channel_credentials(ca, key, cert)
                with grpc.secure_channel(
                    args.target, credentials, options=wire.OPTIONS
                ) as channel:
                    Worker(channel, args.id, Path(scratch)).run(stop)
                return 0 if not stop.is_set() else 1
            if not 1 <= args.timeout <= 3600:
                raise ValueError("Batch timeout must be 1-3600 seconds")
            batch = Batch(
                build_manifest(args.input),
                TransformConfig(args.width, args.height),
                Path(scratch),
                args.output,
                _pins(args.allow),
            )
            credentials = grpc.ssl_server_credentials(
                [(key, cert)], ca, require_client_auth=True
            )

            with listener(batch, args.listen, credentials):
                deadline = monotonic() + args.timeout
                while not batch.done():
                    if stop.wait(0.1) or monotonic() >= deadline:
                        batch.cancel()
                        break
                stop.wait(0.4)
            sys.stdout.write(json.dumps(batch.results, sort_keys=True) + "\n")
            return (
                0
                if all(result[0] == "succeeded" for result in batch.results.values())
                else 1
            )
        except wire.IndeterminateError:
            sys.stderr.write("Remote RPC outcome is indeterminate\n")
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
