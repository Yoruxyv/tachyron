# Continuous distributed grayscale processing

The optional `stream` Compose profile runs on Linux x86-64 with Python 3.13.
It uses one file-backed JetStream broker for ingress and replay, three Cassandra
replicas for task ownership and terminal outcomes, and two mTLS workers. The
standalone install and the [finite batch deployment](distributed-batch.md) each
have their own entry points and data.

## First run with the deployment launcher

Use a local Linux x86-64 Docker engine with Docker Engine 28 or newer, the
Compose v2 plugin, Python 3.11 or newer, and `uv`. Free loopback port 8000.
On Linux, install `setfacl` if your user differs from container UID 10001.
Choose a fresh project name and a new child of an owner-controlled directory
outside the checkout. Use one PNG or JPEG up to 1 MiB, such as `red.png` from
the [two-image example](processing.md#reproducible-example).
[Private configuration and permissions](deployment-launcher.md#credentials-and-permissions)

From the checkout, prepare the bundle, check preflight, then start the same
selection after reviewing any warnings or blockers. Set `private` to the
intended new directory.

```sh
project=stream-first
private="$HOME/.local/share/tachyron/$project"
uv run --locked --project apps/server --extra dev python -m scripts.compose_launch prepare \
  --mode stream --project "$project" --config-dir "$private" --input "$PWD/datasets/example/red.png"
python -m scripts.compose_preflight --mode stream --project "$project" \
  --observability --env-file "$private/compose.env"
uv run --locked --project apps/server --extra dev python -m scripts.compose_launch start \
  --mode stream --project "$project" --config-dir "$private"
uv run --locked --project apps/server --extra dev python -m scripts.compose_launch open-dashboard \
  --mode stream --project "$project" --config-dir "$private"
```

Preparation copies the approved image into the private producer mount. It
provisions separate broker credentials for the producer, consumer and broker
operator. The dashboard offers events through the configured producer account.
Keep broker credentials in their private files.
[Preflight and readiness](deployment-preflight.md#readiness-after-startup)

`open-dashboard` opens **Distributed** in an unlocked tab. For older dashboard
or API images, open [the dashboard](http://127.0.0.1:8000), choose **Distributed**,
and enter `operator.token` from the private directory. After refreshing the tab,
rerun `open-dashboard` or unlock manually.
[Launcher access and compatibility](deployment-launcher.md#open-the-managed-dashboard)

### Offer an event and verify its result

1. In the unlocked **Distributed** workspace, open **Stream**. Select `input`
   under **Approved stream input**, leave **Event generation** at `0`, and
   select **Offer event**. When it reports `accepted`, record the event UUID
   shown in the form, its generation and the broker sequence. If it reports
   `indeterminate`, follow the retry guidance below.
2. Select **Start consumer** explicitly. In **Stream**, use **Load stream
   activity** to find the delivery for the broker sequence and note its
   logical event ID. In **Overview → Observed task outcomes**, use that ID
   to locate the `succeeded` row for task 0 and choose **Verify and download**.
   The result is a digest-verified 256 × 256 grayscale PNG.
3. To observe a repeat on this example, return to **Stream**, keep the same
   event UUID and generation, and select **Replay staged event**. Use
   **Load stream activity** to compare broker sequence and delivery count
   against the logical event and its terminal outcome.

| Observation                | What it establishes                                                                                                                                                    |
| -------------------------- | ---------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `accepted` with a sequence | JetStream confirmed a retained offer. Processing still needs an admitted consumer and a committed task result.                                                         |
| `indeterminate`            | The broker may already hold the event. Retry with **Use staged bytes** and **Offer event** using the same UUID and generation. The existing outbox supplies the bytes. |
| Repeated logical ID        | One broker record may have been redelivered, or distinct broker sequences may name the same logical event. Compare the sequence and delivery count.                    |
| Committed logical outcome  | Cassandra records the task's terminal state. For a success, the verified download checks the corresponding bytes.                                                      |

### Audit the retained range before pruning

Choose **Pause consumer** and wait for the workload to stop. Pause other
producer offers so the retained range can stay stable. Select **Audit retained
backlog** and read the captured horizon, retained records, distinct logical
IDs and their dispositions. A deliberate replay can leave repeated retained
records for one logical ID. Inspect any unknown, conflicting or malformed
record before considering a prune. A partial or changing horizon leaves the
exact backlog unconfirmed.

An offer rejected with **Broker capacity refusal** has hit a broker limit.
**Coordinator capacity deferred** describes an accepted delivery that remains
unresolved. Check **Load stream activity** and the audit for the affected
sequence or logical ID. An ACK floor or a zero pending count alone gives
insufficient evidence for pruning. Leave unresolved records retained and use
the [retention checks](#retention-and-limits) before any prune.
[Read the stream diagnostics](jetstream-diagnostics.md#audit-and-independent-replay-of-the-evidence)

Use launcher `stop` with the same mode, project and private directory when
finished. Keep the original volumes and bundle for recovery.
[Managed lifecycle](deployment-launcher.md#inspect-stop-resume-and-restart)

## Deployment

For an experimental raw two-slot selection on the same single broker, see
[two-slot stream processing](distributed-stream-two-slots.md).

For fixed-size color output on a fresh raw project, see
[distributed RGB processing](distributed-rgb.md).

Use a new Compose project and prepare private configuration outside the checkout.
Follow the [batch TLS instructions](distributed-batch.md#start-a-batch) with a DNS
SAN of `consumer` for the coordinator certificate. Set these environment
variables before starting the profile.

| Variable                            | Required file or directory                                                |
| ----------------------------------- | ------------------------------------------------------------------------- |
| `TACHYRON_STREAM_AUTH`              | NATS authorization include with operator, consumer, and producer accounts |
| `TACHYRON_STREAM_OPERATOR_PASSWORD` | Operator password file                                                    |
| `TACHYRON_STREAM_CONSUMER_PASSWORD` | Consumer password file                                                    |
| `TACHYRON_STREAM_PRODUCER`          | Producer directory with its own password file and inputs                  |
| `TACHYRON_STREAM_TLS`               | TLS parent directory with a private subdirectory per service              |

Use a separate password for each identity. Give each producer permission to
publish only to `tachyron.ingress.<username>` and subscribe only to
`_INBOX.<username>.>`. Grant `consumer` publish access to these subjects and
subscribe access to `_INBOX.consumer.>`. The operator also administers retention.

```text
$JS.API.STREAM.INFO.TACHYRON_INGRESS_V1
$JS.API.CONSUMER.INFO.TACHYRON_INGRESS_V1.tachyron-stream-v1
$JS.API.CONSUMER.MSG.NEXT.TACHYRON_INGRESS_V1.tachyron-stream-v1
$JS.ACK.TACHYRON_INGRESS_V1.tachyron-stream-v1.>
```

None of the profile's services publishes a host port. Keep NATS and CQL on the
private Compose networks and permit only trusted services on them. The supplied
NATS profile authenticates clients by password on that network. Worker traffic
uses certificate-bound identities. Keep all named volumes for same-project
recovery.

```sh
docker compose -f compose.stream.yaml --profile stream up -d --build
docker compose -f compose.stream.yaml --profile stream-tools run --rm --no-deps producer \
  --user=producer1 --password-file=/producer/password publish --outbox=/state \
  --event-id=5bf5a7ef-4f2f-4f01-ac09-14fc750d5545 --image=/producer/input.png
docker compose -f compose.stream.yaml --profile stream-tools run --rm --no-deps operator \
  --user=operator --password-file=/run/operator-password status
```

## Opt-in clustered JetStream preview

The clustered preview uses one processing slot. Use the cluster overlay on
its own. The stream consumer refuses a combined selection with the
[two-slot overlay](distributed-stream-two-slots.md) before workload admission.

Use a fresh raw stream project on native Linux x86-64 with local Docker Engine
28 or newer, Compose 2.24.4 or newer, the `acl` utilities, and the locked server
environment. Allow four private bridges and enough space for three independent
broker volumes. The managed launcher and dashboard continue to use one broker.
An existing project, pending managed receipt, or private bundle cannot be
adopted or converted by this command.

```sh
uv run --locked --project apps/server --extra stream python -m scripts.compose_stream_cluster \
  --project my-stream-r3 --config-dir /private/my-stream-r3 --input /private/synthetic.png
```

The fresh-start command provisions worker mTLS and scoped NATS role credentials.
It also creates a separate route credential, stored only in owner-private
broker configuration files. Each broker binds its authenticated route listener
to the broker-only bridge. The private ingress bridge provides fixed client
endpoints `broker`, `broker2`, and `broker3`. No broker port is published to the
host. Clients try the fixed roster with bounded attempts. The ingress stream,
advisory stream, and durable pull consumer have three file-backed replicas.
Each Raft group needs a majority of two. The application consumer continues
to process one delivery at a time.

Use the same project, environment file, and both Compose files for all raw
operations after startup. Clear shell overrides for `TACHYRON_STREAM_*` and
`COMPOSE_*` so Compose uses the selected bundle. From the repository root:

```sh
cluster() {
  docker compose -p my-stream-r3 --env-file /private/my-stream-r3/compose.env \
    -f compose.stream.yaml -f compose.stream.cluster.yaml --profile stream "$@"
}
cluster --profile stream-tools run --rm --no-deps producer \
  --user=producer1 --password-file=/producer/password publish --outbox=/state \
  --event-id=5bf5a7ef-4f2f-4f01-ac09-14fc750d5545 --image=/producer/input
cluster --profile stream-tools run --rm --no-deps operator \
  --user=operator --password-file=/run/operator-password status
```

If one broker process stops, retain its named volume and restart that same
service. A producer accepts an offer only on confirmed PubAck. During quorum
loss, preserve each indeterminate outbox entry and its staged bytes. Restore
the original broker members and verify operator status before retrying with
the same UUID, omitting `--image`. A repeated retained sequence can resolve to
the same Cassandra result. Reconcile it against the ACK floor, authoritative
task outcome, and committed output before pruning. If the consumer needs to
resume, use `cluster up -d --no-deps --no-build --no-recreate consumer` after
verifying quorum and the retained project. Pause it for operator inspection.

An interrupted fresh start can leave a private bundle or partial resources.
Inspect and preserve them. Use a separate unused project and bundle for a
fresh attempt. After a forced launcher exit, verify that its processes and
Docker operations have ended before clearing an abandoned operation lock.
Follow the [launcher recovery procedure](deployment-launcher.md#inspect-interrupted-startup-or-restore).
Keep all original volumes and the private bundle for recovery.

This preview qualifies broker-process interruption on a single Docker host.
Physical-host failover, physical power-loss durability, broker replacement
with an empty volume, managed credential rotation for this topology, and
multi-slot processing remain outside its scope.

## Acceptance, replay, and recovery

The producer stages the exact bytes before offering them to the broker. An
`accepted` receipt includes the broker sequence. A `rejected` receipt lets the
caller retry after resolving the reported limit. An `indeterminate` receipt
means the broker might already hold the event. Retry with the same UUID,
generation, account, and outbox volume, omitting `--image` to reuse staged bytes.
A duplicate PubAck refers to a stream-wide message ID. The producer makes a
bounded fresh offer without that ID to confirm that the broker stored these
bytes. If the fresh offer cannot be confirmed, the receipt stays indeterminate.
`--replay` reoffers an accepted event under the same identity. An intentional
reprocessing request uses a new `--generation`. Reusing the same identity with
different bytes produces a conflict.

The consumer ACKs only after an authoritative Cassandra read confirms the
terminal row and the published bytes pass integrity verification where required.
Restart the consumer with the original project and volumes after loss of quorum,
a broker disconnect, or an uncertain ACK. Check the JSON consumer logs, pending
counts, and exhaustion advisories. Fix missing or corrupt committed bytes from
the original evidence before resuming the affected event. A delivery can exhaust
its five attempts while remaining in broker storage. Investigate the reported
sequence and restore the underlying dependency or bytes before operator-led
replay. Preserve invalid or conflicting accepted payloads for reconciliation.

## Retention and limits

JetStream stores up to 16 MiB or 256 ingress records and rejects new offers when
full. It has no age-based eviction. Each input is capped at 1 MiB. The durable
consumer has a configured `MaxAckPending` of 16, and this profile processes one
delivery at a time. The outbox holds up to 128 distinct events and the
coordinator volume holds up to 256 distinct events. Each coordinator event
includes a sealed input and a result budget of 1 MiB. Broker pruning frees
ingress space only. Plan a separate project when the local event or outbox cap
is reached, retaining the original volumes for reconciliation.

To inspect or prune retained records, stop the consumer so the operator can
lock the same state volume. Pass `--state=/state --cassandra=db1 --cassandra=db2
--cassandra=db3 --start=<first> --through=<last>` to `inspect` or `prune` in the
operator command above. A checkpoint covers at most 64 sequences. Pruning
requires a range within the durable ACK floor and checks each retained event
against Cassandra and the committed result. Unresolved records stay retained.

The deployment is a bounded, single-broker preview. Cassandra task metadata and
the coordinator's local result volume have different durability guarantees.
The supported recovery model uses retained volumes after a process restart.
