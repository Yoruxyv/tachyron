# JetStream stream diagnostics

The authenticated distributed dashboard displays several sources for the optional
stream profile. The existing summary poll reads cached JetStream counters from
the active consumer's two-second collector. Collection uses the existing stream,
consumer, and optional advisory reads. Stream and consumer INFO responses can
come from adjacent instants. Counts can be stale or unavailable. A stale sample
keeps its original timestamp. An unavailable advisory reading can coexist with
available stream and consumer readings.

| Observation                                                 | Scope                                                                                                                                               |
| ----------------------------------------------------------- | --------------------------------------------------------------------------------------------------------------------------------------------------- |
| Retained records and bytes                                  | The file-backed ingress stream, including duplicate and unresolved records                                                                          |
| Pending, ACK-pending and unacknowledged redelivered records | The durable pull consumer reports these separately. The redelivered gauge can include records that exhausted delivery                               |
| ACK floor                                                   | The stream sequence reported by the durable consumer. It does not establish a task outcome or permit pruning an unresolved record                   |
| Decoded deliveries and repeated logical IDs                 | The current API observer's bounded accounting. A repeated logical ID can arise from redelivery of one record or delivery of separate broker records |
| Durable ingress confirmations                               | First confirmed outbox acceptances seen by this API process. A reused receipt or successful deliberate replay does not confirm a new logical event  |
| Verified terminal outcome                                   | A serial Cassandra task read with the required result bytes verified before the ACK attempt                                                         |

JetStream reports each redelivered message once in `num_redelivered` until its
acknowledgement. [NATS consumer information](https://pkg.go.dev/github.com/nats-io/nats.go/jetstream#ConsumerInfo)

The panel reads the in-memory observer counters directly. The rate chart uses
throttled samples. A burst while the consumer is paused can advance the panel
counters before its next rate sample is recorded.

**Load stream activity** calls `GET /api/distributed/v1/stream` on demand under
the existing operator authorization and no-store policy. The view contains at
most 40 boundaries. The evidence export contains up to 128 boundaries and both
views count omitted records. A delivery carries the broker sequence and its
one-based delivery count. An ACK confirmation failure retains the terminal
verification that preceded the attempt. A new observer starts a new activity
window. Connect historical evidence by deployment, observer and logical ID.
Offsets belong to one observer's monotonic clock. The observed topology panel
can independently attribute cgroup readings to the broker's container lifetime.
JetStream's durable counters describe the stream and consumer and can survive a
broker process restart. Container lifetime applies to the separately observed
resource readings.

**Replay staged event** preserves the event UUID, generation, pipeline, and
immutable bytes. A new generation of the same UUID creates a different logical
event and needs an approved input when first offered. A different input for
the same staged identity is refused. The consumer reports separate conflicts
when incompatible payloads were already accepted by the broker. Exhaustion
advisories count broker records and can outlive a delivery attempt. The displayed
capacity limits come from the validated DiscardNew profile. Existing pruning and
checkpoint rules still require a verified terminal outcome.

## Audit and independent replay of the evidence

Use **Pause consumer**, then **Audit retained backlog** to scan the bounded
retained range. The view reports the captured first sequence and watermark,
distinct logical IDs, duplicate identical payload records, conflicting IDs,
invalid records, known pending and unknown IDs. The exact logical total is
available only when the captured horizon stays stable and all logical
dispositions are known. Malformed records and conflicting payloads are tracked
separately and can remain retained even when the logical backlog is zero.

The raw export includes each scanned sequence with its logical key and input
digest. Undecodable records carry null key and digest. The verifier checks the
declared horizon and inventory and checks receipt and delivery semantics. The
consumer records the confirmed Cassandra task before attempting a broker ACK.
Every acknowledged or ACK-indeterminate delivery in a full export must match
its ordinal-zero task row, even when older activity records have been dropped.
The stream section labels exported observations as historical and reports
independent corroboration separately.

```text
python scripts/recompute_distributed.py export.json --stream-reference independent.json
```

The optional 256 KiB reference contains `version: 1`, `deployment_id` and
`clock_scope`. For a quiescent broker, add `broker` with the observed counters
from independently captured stream, consumer, and advisory INFO. For a paused
audit, add `inventory` and `dispositions` produced by independently enumerating
retained broker records and reading the corresponding rows at `LOCAL_SERIAL`.
Optional `receipts` contain `event` and `sequence` from independently retained
producer confirmations in the window. Optional `terminal_rows` contain
`workload`, `revision`, `attempt`, `state`, and `digest`. Set `ledger_consistency`
to `LOCAL_SERIAL` for audit or terminal references. Corroborate result bytes
and decoded pixels separately. The verifier reports exact matching subsets and
does not authenticate files on disk. Existing evidence without a stream
diagnostics section retains its original verification behavior.
