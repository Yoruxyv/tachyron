# Two-slot raw stream processing

The stock and managed stream paths process one event at a time. The optional
raw overlay permits two deliveries within the same consumer, single-broker
JetStream profile, and Cassandra ledger. It uses the same two workers.

## Use the opt-in overlay

Prepare a fresh raw project using the [raw stream setup](distributed-stream.md#deployment).
Use `compose.stream.yaml` followed by `compose.stream.two-slots.yaml` for all
commands on that project. Enable `stream` for startup and add `stream-tools`
for the published producer and operator one-offs. For example:

```sh
docker compose -p "$project" --env-file "$settings" \
  -f compose.stream.yaml -f compose.stream.two-slots.yaml \
  --profile stream up -d --build
```

The first internal mTLS listener enrolls only `worker1` on port 5443. The
second enrolls only `worker2` on port 5444. Keep both ports on the existing
private worker network. Each worker still authenticates and advertises one
slot. Use the stock single-broker configuration. Do not combine
`compose.stream.two-slots.yaml` with `compose.stream.cluster.yaml`. The
consumer refuses this combination before connecting to the broker or opening
workload state.

## Read completion and recovery

A matching duplicate can park inside the two-delivery budget while its leader
has a live owner. It does not start another worker. The coordinator can ACK
the duplicate only after checking its own sealed identity and authoritative
terminal result. A changed payload for the same logical identity remains
retained. Use the existing inspection path when the consumer is stopped.

Independent events can finish and ACK in either order. A higher sequence can
finish while a lower one delays the ACK floor. The existing paused prune
procedure still requires a range below the confirmed floor and verifies each
record separately. On stop or uncertainty the consumer stops pulling and
joins both owned jobs before releasing its state. Use the original volumes to
reconcile accepted or committed work after an interruption.

Each slot uses a fixed staging directory. The stream-wide event count, broker
limits, per-event spool and transfer limits stay in force. A parked duplicate
uses a delivery permit even though it has no worker. This can reduce
concurrency when the ingress queue contains duplicates.
