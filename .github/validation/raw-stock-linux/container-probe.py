"""Bounded read-only observations from disposable raw Compose service namespaces."""
from contextlib import contextmanager
import json
from pathlib import Path
import secrets
import socket
import sys


def denial(result, reason):
    if not result:
        raise ValueError(reason)


def worker(target, peers):
    import grpc
    from google.protobuf.struct_pb2 import Struct
    from tachyron.remote import wire

    identity = Path("/tls")
    ca = (identity / "ca.pem").read_bytes()
    key = (identity / "key.pem").read_bytes()
    cert = (identity / "cert.pem").read_bytes()
    request = wire.record(worker="worker2", incarnation="1"*32, version=wire.VERSION,
                          runtime=wire.runtime(), capacity=1)
    cases = (
        (grpc.ssl_channel_credentials(ca, key, cert), grpc.StatusCode.PERMISSION_DENIED),
        (grpc.ssl_channel_credentials(ca), grpc.StatusCode.UNAVAILABLE),
    )
    for credentials, expected in cases:
        with grpc.secure_channel(target + ":5443", credentials, options=wire.OPTIONS) as channel:
            register = channel.unary_unary(f"/{wire.SERVICE}/Register",
                                          request_serializer=Struct.SerializeToString)
            try:
                register(request, timeout=wire.CONTROL_TIMEOUT)
            except grpc.RpcError as exc:
                denial(exc.code() == expected, "unexpected-worker-auth-outcome")
                if expected is grpc.StatusCode.PERMISSION_DENIED:
                    denial(exc.details() == "Worker name differs from certificate binding",
                           "unexpected-pin-identity-outcome")
            else:
                raise ValueError("unauthorized-worker-rpc-accepted")
    for value in peers:
        ip, port = value.split(":")
        try:
            with socket.create_connection((ip, int(port)), timeout=2):
                raise ValueError("cross-network-connection-accepted")
        except OSError:
            pass
    return {"wrong_worker_name": "pin-mismatch-refused", "absent_client_certificate": "refused",
            "private_peer_routes_refused": len(peers)}


def runtime(target):
    import grpc
    import sys
    from threading import Event
    from types import ModuleType
    from google.protobuf.struct_pb2 import Struct
    from tachyron.remote import wire

    identity = Path("/tls")
    credentials = grpc.ssl_channel_credentials(
        (identity / "ca.pem").read_bytes(),
        (identity / "key.pem").read_bytes(),
        (identity / "cert.pem").read_bytes(),
    )
    legacy = ModuleType("pinned_legacy_worker")
    sys.modules[legacy.__name__] = legacy
    exec(LEGACY_WORKER_SOURCE, legacy.__dict__)
    output = {}
    with grpc.secure_channel(target + ":5443", credentials, options=wire.OPTIONS) as channel:
        try:
            legacy.Worker(channel, "worker1", Path("/scratch")).run(Event())
        except grpc.RpcError as exc:
            if (exc.code() != grpc.StatusCode.FAILED_PRECONDITION
                    or exc.details() != "Unsupported protocol or runtime"):
                raise RuntimeError("Legacy transport did not refuse on compatibility") from None
            output["legacy_worker"] = exc.code().name
        else:
            raise AssertionError("Legacy worker must be refused")
        register = channel.unary_unary(f"/{wire.SERVICE}/Register",
                                       request_serializer=Struct.SerializeToString)
        for key, fingerprint in (("wrong_pillow", "resize-rgb-v1/pillow-0"),
                                 ("wrong_pipeline", wire.runtime())):
            request = wire.record(worker="worker1", incarnation="3"*32, version=wire.VERSION,
                                  runtime=fingerprint, capacity=1)
            try:
                register(request, timeout=wire.CONTROL_TIMEOUT)
            except grpc.RpcError as exc:
                if exc.code() != grpc.StatusCode.FAILED_PRECONDITION:
                    raise RuntimeError("Incompatible transport was not refused") from None
                output[key] = exc.code().name
            else:
                raise AssertionError("Incompatible runtime must be refused")
    return output


def ledger(batch, total):
    from tachyron.remote.ledger import connect

    with connect(["db1", "db2", "db3"]) as state:
        rows = [state.read_task(batch, ordinal) for ordinal in range(int(total))]
    return [{"state": row.state, "digest": row.digest, "worker": row.worker, "size": row.size}
            for row in rows]


def protocol_observation(reader):
    for _ in range(8):
        line = reader.readline(8192).strip().lower()
        if line == b"pong":
            return "success"
        if line.startswith(b"-err") and b"authorization violation" in line:
            return "auth-refused"
        if line.startswith(b"-err") and b"permissions violation" in line:
            return "permission-refused"
        denial(line == b"+ok" or line.startswith(b"info "), "unexpected-broker-response")
    raise ValueError("broker-observation-bound")


@contextmanager
def producer_connection(password):
    with socket.create_connection(("broker", 4222), timeout=3) as connection:
        with connection.makefile("rb") as reader:
            denial(reader.readline(8192).startswith(b"INFO "), "unexpected-broker-greeting")
            options = {"user": "producer1", "pass": password, "verbose": False}
            connection.sendall(b"CONNECT " + json.dumps(options).encode() + b"\r\nPING\r\n")
            yield connection, reader


def broker():
    # The wire replies let the test distinguish the two server refusals without
    # inspecting client retry callbacks or surfacing server text.
    with producer_connection(secrets.token_urlsafe(32)) as (_, reader):
        denial(protocol_observation(reader) == "auth-refused", "broker-auth-refusal-unverified")
    password = Path("/producer/password").read_text(encoding="ascii").strip()
    with producer_connection(password) as (connection, reader):
        denial(protocol_observation(reader) == "success", "fixture-producer-auth-unverified")
        connection.sendall(b"PUB $JS.API.STREAM.INFO.TACHYRON_INGRESS_V1 2\r\n{}\r\nPING\r\n")
        denial(protocol_observation(reader) == "permission-refused", "producer-scope-refusal-unverified")
    return {"wrong_password": "refused", "producer_operator_subject": "refused"}


if __name__ == "__main__":
    choice, *args = sys.argv[1:]
    try:
        if choice == "worker":
            result = worker(args[0], args[1:])
        elif choice == "runtime":
            result = runtime(*args)
        elif choice == "ledger":
            result = ledger(*args)
        else:
            denial(choice == "broker" and not args, "unknown-probe")
            result = broker()
        print(json.dumps(result))
    except ValueError as exc:
        known = {"unexpected-broker-greeting", "unexpected-broker-response", "broker-observation-bound",
                 "broker-auth-refusal-unverified", "fixture-producer-auth-unverified", "producer-scope-refusal-unverified"}
        if len(exc.args) == 1 and isinstance(exc.args[0], str) and exc.args[0] in known:
            print(f"BLOCKER {exc.args[0]}: unexpected broker probe outcome")
        raise SystemExit(1) from None
    except Exception as exc:
        # Credentials and transport warnings remain in captured process output.
        sys.stderr.write(f"Scoped probe failed: {type(exc).__name__}\n")
        raise SystemExit(1) from None
