# Continuous distributed grayscale processing

The optional `stream` Compose profile runs on Linux x86-64 with Python 3.13.
It uses one file-backed JetStream broker for ingress and replay, three Cassandra
replicas for task ownership and terminal outcomes, and two mTLS workers. The
standalone install and the [finite batch deployment](distributed-batch.md) each
have their own entry points and data.

## Deployment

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
