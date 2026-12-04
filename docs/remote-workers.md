# Remote worker transport

D2 adds an optional, one-batch transport preview for Linux x86-64 on CPython 3.13. A local operator admits one folder and a fixed Resize + Grayscale transform. Worker agents pull over a separate mTLS gRPC listener and execute through Tachyron's existing contained spawn runner. Each agent advertises one processing slot. The listener defaults to loopback, and the standalone CLI, dashboard, API, SQLite databases and benchmark evidence maintain their existing contracts.

## Run the preview

Install the optional extra from the pinned project lock.

```sh
uv sync --locked --project apps/server --extra remote
```

Use an operator-controlled private CA, a server certificate with a SAN matching the worker target hostname, and a distinct leaf certificate and private key per worker. Give each agent only the CA certificate and its own credentials. The coordinator takes a JSON object mapping worker names to SHA-256 fingerprints of the DER leaf certificates, without colons. For example, derive a pin with:

```sh
openssl x509 -in worker-a.pem -outform DER | openssl dgst -sha256
```

Use existing private scratch directories and a new output path outside the input dataset. Run the coordinator within a private network and explicitly bind the intended interface for workers in separate containers. No HTTP route or public listener needs to be enabled.

```sh
uv run --no-sync --project apps/server python -m tachyron.remote coordinator \
  --listen 10.0.0.2:5443 --ca ca.pem --cert coordinator.pem --key coordinator.key \
  --allow workers.json --scratch /var/tmp/tachyron --input ./images --output ./remote-results
```

```sh
uv run --no-sync --project apps/server python -m tachyron.remote worker \
  --target coordinator.example.test:5443 --id worker-a --ca ca.pem \
  --cert worker-a.pem --key worker-a.key --scratch /var/tmp/tachyron
```

The coordinator writes a JSON map from manifest-relative names to `[outcome, worker]` on standard output and exits successfully only when all outputs are confirmed. The output directory uses the existing hashed image naming rule. Each run starts with an exclusive output directory. A worker logs a bounded, sanitized error and exits nonzero if it cannot settle a transport response.

## Wire contract

The protobuf service name is `tachyron.worker.v1.WorkerTransport`. The schema uses Protobuf well-known `Struct` control messages and binary `BytesValue` frames. Control fields below are required unless the response omits a claim. Integer fields are decoded as exact, bounded integers. Unsupported protocol versions and runtime fingerprints are rejected at registration. Use additive fields for compatible extensions. Version changes are required for incompatible changes.

| RPC       | Required request fields                                                              | Response and ownership                                                                                                                                                                                             |
| --------- | ------------------------------------------------------------------------------------ | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------ |
| Register  | `worker`, `incarnation`, `version`, `runtime`, `capacity=1`                          | Returns `session`, `version`. Registration replay with the same incarnation returns the same session. A replacement incarnation waits until any previous active claim settles.                                     |
| Pull      | `session`, `request`                                                                 | Returns `state` as `idle`, `done`, or `claimed`. A claim includes `claim`, `size`, `sha256`, `width`, `height`. Repeating a request preserves its claim identity and cannot allocate another image.                |
| Heartbeat | `session`, `claim`, `available=0`                                                    | Returns the current `state`. The coordinator's monotonic clock governs the attempt. Heartbeats convey ownership status and capacity while the slot is busy.                                                        |
| Download  | `session`, `claim`                                                                   | Streams the authorized input as raw byte frames. The original input path and any arbitrary filesystem path are absent from the wire.                                                                               |
| Upload    | Metadata `session`, `claim`, decimal `size`, `sha256`. Stream bounded binary frames. | Atomically publishes one output after length, hash, PNG envelope and ownership checks. Returns `state=succeeded`, `sha256`. An identical retry returns the prior receipt, and a conflicting candidate is rejected. |
| Fail      | `session`, `claim`, `code`                                                           | Records a bounded failure category and returns its `state`. Current codes are `image_failed`, `worker_failed`, `resource_limit` and `cancelled`.                                                                   |

Incarnation, session, pull request and claim IDs are 32 lowercase hexadecimal characters. Digests are 64 lowercase hexadecimal characters. The runtime field includes the fixed `resize-grayscale-v1` pipeline and exact Pillow version. Transport assumes trusted operators who issue certificates privately and control the input, output and scratch parents. Binding a certificate to an enrolled name does not grant access to any other worker's claims.

## Bounds and failure behavior

Admission preserves local image and dataset limits and permits up to eight enrolled agents. Each agent stages and processes one image at a time with a single owned spawn worker. Transfers cap frame length at 256 KiB and individual length at 32 MiB, and the coordinator reserves space against the manifest aggregate budget before upload. Pending, active and completed outcomes fit one bounded manifest. Upload staging uses private temporary files and cleanup on error and cancellation. Completed bytes are flushed before an exclusive output link is created.

Control RPCs have 3-second deadlines and data RPCs have 25-second deadlines. The listener rejects missing or unbounded deadlines. Clients attempt at most three calls for transient unavailability, RPC deadlines or an upload already in progress, using the same intent. Exhausting retries leaves ownership indeterminate. The worker checks cancellation during transfer and processing, and lets an already-running local image finish under existing spawn containment. It never publishes a revoked attempt. The preview uses a 90-second ceiling per claim and a configurable overall batch deadline. Work whose ownership cannot be reconciled is recorded as indeterminate. D2 does not reassign expired work.

This batch controller is transient. Its session and result receipts disappear on coordinator restart, even if an output file survives. A new batch uses a new destination. D3 owns the durable task ledger, publish fencing across coordinator restarts and ambiguous Cassandra write recovery. D1 host headroom and storage durability remain open, as do broader platform and physical LAN claims. JetStream ingestion and G6 stream feasibility remain gated before D4.

Run the focused tests in the supported Linux environment with the dev extra:

```sh
uv sync --locked --project apps/server --extra dev
uv run --no-sync --project apps/server pytest apps/server/tests/test_remote_workers.py -q
```
