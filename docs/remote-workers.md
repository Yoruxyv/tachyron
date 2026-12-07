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

## Validate two physical hosts

Use this procedure for the durable [distributed batch](distributed-batch.md)
on a trusted private LAN. The examples use Bash on two physical Linux x86-64
hosts with local Docker engines. Record the product revision, host OS and CPU,
Docker and Compose versions, link type, and timestamps on both hosts. Use fresh
project names, synthetic data and private working directories. Plan capacity for
the topology selection plus one temporary bridge on the first host.

Before publishing anything, have the network operator confirm that the first
host's chosen private IPv4 address is reachable only as intended and that TCP
5443 will accept traffic from the second host's address only. For Linux Docker,
enforce this on the forwarding path or at a dedicated network boundary. An
ordinary host input rule may not govern Docker's published ports. Stop if the
restriction cannot be verified. Keep Cassandra, broker endpoints and the
dashboard off the LAN. [Docker port publishing](https://docs.docker.com/engine/network/port-publishing/)
and [Docker firewall guidance](https://docs.docker.com/engine/network/packet-filtering-firewalls/).

### First host

In the repository root, start a fresh shell with your local context selected
and no inherited `COMPOSE_*` or `TACHYRON_*` settings. Set the first host's
actual private IPv4 address and verify that ports 8000 and 5443 are free.

```bash
set -euo pipefail
export LAN_COORDINATOR_IP='<first-host-private-ipv4>'
export COMPOSE_DISABLE_ENV_FILE=1
project="tachyron-lan-$(date +%s)"
```

Check that `docker ps --all`, `docker network ls` and `docker volume ls` have no
resources with the project label `com.docker.compose.project=$project` or a name
in the selected project's namespace. Then prepare the fixture and bundle.

```bash
lab=$(mktemp -d)
mkdir -m 755 "$lab/inputs"
setfacl -m u:10001:x "$lab"

uv run --locked --project apps/server --extra dev python - "$lab/inputs" <<'PY'
import sys
from pathlib import Path
from PIL import Image

for value in range(128):
    with Image.new("RGB", (1024, 1024), (value, value, value)) as image:
        image.save(Path(sys.argv[1]) / f"{value:03d}.png")
PY
uv run --locked --project apps/server --extra dev python -m scripts.compose_launch prepare \
  --mode batch --project "$project" --config-dir "$lab/private" --input "$lab/inputs" --topology

cat > "$lab/lan.yaml" <<'YAML'
services:
  coordinator:
    networks:
      lan-ingress: {}
    ports:
      - target: 5443
        published: '5443'
        host_ip: '${LAN_COORDINATOR_IP:?Set the first host private IPv4 address}'
        protocol: tcp
networks:
  lan-ingress: {}
YAML

compose=(docker compose --project-directory "$PWD" -p "$project"
  --env-file "$lab/private/compose.env" --profile distributed
  -f compose.distributed.yaml -f compose.observability.batch.yaml
  -f compose.topology.batch.yaml -f "$lab/lan.yaml")
"${compose[@]}" config --format json > "$lab/model.json"
```

Review the private model. Only `coordinator` joins `lan-ingress` and publishes
TCP 5443 on the selected address. Only the dashboard publishes loopback port 8000. The manual test overlay is outside the managed launcher's stock
selection. Use direct Compose for this disposable project. Build `worker1`,
start the named services, and keep `worker2` off this engine.

```bash
"${compose[@]}" up -d --build --wait db1 db2 db3 coordinator dashboard worker1
worker_container=$("${compose[@]}" ps --all --quiet worker1)
worker_image=$(docker container inspect --format '{{.Image}}' "$worker_container")
docker image save --output "$lab/worker-image.tar" "$worker_image"
sha256sum "$lab/worker-image.tar"
printf '%s\n' "$worker_image"
```

Send the worker image and only `private/tls/worker2/{ca.pem,cert.pem,key.pem}` to
the second operator through an approved private channel. Verify the archive
SHA-256 and image ID independently. Keep the coordinator key, worker1 key,
allowlist and operator token on the first host. The prepared coordinator leaf
has the DNS SAN `coordinator`. Keep that literal name in the worker target and
map it to the first host's address inside the worker container.

### Second host

Place the three worker files in an owner-only directory with readable files
for container UID 10001. If that UID differs from your user, use the same Linux
ACL approach as the [launcher](deployment-launcher.md#credentials-and-permissions).
Use the verified image archive and original image ID.

```bash
set -euo pipefail
export LAN_COORDINATOR_IP='<first-host-private-ipv4>'
worker_image='<verified-sha256-image-id>'
tls='<absolute-private-worker2-tls-directory>'
worker_name="tachyron-lan-worker2-$(date +%s)"
sha256sum worker-image.tar
docker image load --input worker-image.tar
docker image inspect --format '{{.Id}}' "$worker_image"
docker run -d --pull=never --name "$worker_name" --label "org.tachyron.lan-test=$worker_name" \
  --platform linux/amd64 --cpus 1 --memory 512m --init \
  --add-host "coordinator:$LAN_COORDINATOR_IP" \
  --tmpfs /scratch:uid=10001,gid=10001,mode=0700,size=256m \
  --mount "type=bind,source=$tls,target=/tls,readonly" \
  -e TACHYRON_DISTRIBUTED_TELEMETRY=1 "$worker_image" \
  worker --target=coordinator:5443 --id=worker2 --scratch=/scratch \
  --ca=/tls/ca.pem --cert=/tls/cert.pem --key=/tls/key.pem
```

### Observe and clean up

1. On the first host, unlock the Distributed workspace on loopback with the
   prepared token and select **Start or resume batch**. Confirm current
   authenticated sessions for both pinned workers. If `worker2` exhausted its
   initial connection retries before admission, start its same container with
   `docker start "$worker_name"` on the second host. Record one confirmed
   committed task per physical host from the ledger evidence. A TCP probe,
   connected host or worker startup message alone does not establish this.
2. Save the export and verified committed downloads with their task identities
   using the [offline verification workflow](distributed-evidence.md). The
   sorted inputs `000.png` through `127.png` should produce 256 × 256 `L` PNGs
   with each pixel equal to the number in the input filename. Check the decoded
   pixels separately from the archive or result SHA-256. For example, after
   identifying the result for `007.png`, set `png` to its local download path.

   ```bash
   uv run --locked --project apps/server --extra dev python - "$png" 7 <<'PY'
   import sys
   from PIL import Image

   with Image.open(sys.argv[1]) as image:
       value = int(sys.argv[2])
       assert (image.format, image.mode, image.size) == ("PNG", "L", (256, 256))
       assert image.getextrema() == (value, value)
   PY
   ```

3. For the fault trial, use a fresh disposable batch and capture an active
   `worker2` task and attempt in **Task ownership and recovery** before the
   second operator disconnects that host's dedicated test link. Keep host 1
   running. Record physical link down/up times, the observed lease expiry,
   the replacement attempt and its revision, and the committed result. Reconnect and
   capture an authenticated stale-attempt refusal if an old upload actually
   reaches the coordinator. Keep the refusal criterion pending if the worker
   exits or drops the old attempt before it uploads. The
   [recovery evidence guide](distributed-recovery.md) describes the exact
   `FAILED_PRECONDITION` observation and how to retain it without session or
   fence secrets. Repeat parity checks on the replacement result.
4. Save sanitized evidence. Verify the second container's full ID and unique
   test label before removing that one container. On the first host, compare
   the project's full resource IDs and Compose project labels with the recorded
   disposable inventory before `"${compose[@]}" down --volumes`. Stop if
   ownership is ambiguous or a foreign container is attached. Have the network
   operator remove the temporary access rule and confirm TCP 5443 is no longer
   published. Reconcile initial and final container, volume and network
   inventories on both hosts. Retain only the intended evidence and handle the
   private test credentials under the same access controls as the bundle.

Container-only trials can check configuration and protocol behavior. Physical
worker participation, observed link loss and a stale-attempt refusal still need
the corresponding observations on the two-host setup.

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
