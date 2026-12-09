"""Bounded read-only observations from disposable raw Compose service namespaces."""
import asyncio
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
                register(request, timeout=4)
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


def ledger(batch, total):
    from tachyron.remote.ledger import connect

    with connect(["db1", "db2", "db3"]) as state:
        rows = [state.read_task(batch, ordinal) for ordinal in range(int(total))]
    return [{"state": row.state, "digest": row.digest, "worker": row.worker, "size": row.size}
            for row in rows]


async def broker():
    from nats.aio.client import Client
    from nats.errors import AuthorizationError, Error

    server = "nats://broker:4222"
    auth_errors = []

    async def capture(error):
        auth_errors.append(error)

    password = Path("/producer/password").read_text(encoding="ascii").strip()
    client = Client()
    try:
        await client.connect(server, user="producer1", password=secrets.token_urlsafe(32),
                             max_reconnect_attempts=1, allow_reconnect=False, connect_timeout=2,
                             error_cb=capture)
    except Error as exc:
        denial(any(isinstance(value, AuthorizationError) or "authorization violation" in str(value).lower()
                   for value in [exc, *auth_errors]),
               "broker-auth-refusal-unverified")
    else:
        await client.close()
        raise ValueError("broker-accepted-wrong-password")
    client = Client()
    auth_errors.clear()
    await client.connect(server, user="producer1", password=password, max_reconnect_attempts=1,
                         allow_reconnect=False, connect_timeout=2, error_cb=capture)
    try:
        await client.publish("$JS.API.STREAM.INFO.TACHYRON_INGRESS_V1", b"{}")
        await client.flush(timeout=2)
        denial(any("permissions violation" in str(error).lower() for error in auth_errors),
               "producer-scope-refusal-unverified")
    finally:
        await client.close()
    return {"wrong_password": "refused", "producer_operator_subject": "refused"}


if __name__ == "__main__":
    choice, *args = sys.argv[1:]
    try:
        if choice == "worker":
            result = worker(args[0], args[1:])
        elif choice == "ledger":
            result = ledger(*args)
        else:
            denial(choice == "broker" and not args, "unknown-probe")
            result = asyncio.run(asyncio.wait_for(broker(), timeout=18))
        print(json.dumps(result))
    except Exception as exc:
        # Credentials and transport warnings remain in captured process output.
        sys.stderr.write(f"Scoped probe failed: {type(exc).__name__}\n")
        raise SystemExit(1) from None
