# Cassandra storage diagnostics

The optional distributed dashboard displays the task metadata ring in the
existing authenticated batch and stream preview. The operator uses the same
private snapshot directory as [deployment topology](distributed-topology.md).
The API reads only bounded files on its read-only mount. It issues no topology
queries or Docker commands when a browser polls. Application workers never
require Cassandra administration privileges.

The API checks the ring and placement semantics before projecting a capture.
It caches validation by the exact bounded file contents and reevaluates
deployment scope and freshness on each request. Contradictory captures remain
indeterminate, even if their schema and fingerprints appear consistent.

## Capture a ring and selected task partitions

```text
python scripts/collect_cassandra_diagnostics.py --project example-stream --profile stream --directory <private-snapshot-directory>
```

The capture defaults to up to eight partitions from recent authenticated task
rows. Repeat `--task WORKLOAD_ID ORDINAL` to inspect up to eight particular
partitions. A missing CQL row leaves that partition outside verified coverage.
The capture joins on workload and `ordinal % 16`, the two partition fields.
An ordinal is a clustering key and can identify a different task in the same
partition. The signed 64-bit Murmur3 token travels as decimal text.

The collector pins its CQL observer to `db1` and uses Cassandra 5.0.9 and driver
3.30.1 from the Compose preview. It checks driver token ownership against local
and peer system tables and independently checks the node roster, rack and
membership state with `nodetool status`. It compares the prepared routing key's
driver token with the exact row's CQL `token(batch_id, shard)`. It checks natural
replicas against `nodetool getendpoints` and derives the expected RF3 set by
walking the observed single-rack vnode ring. The collection repeats the ring
fingerprint and Compose and API scope checks before atomic publication.

Placement verification supports the approved single-DC, single-rack RF3
configuration with three or four normal members. A rejected capture replaces
the active file with an indeterminate marker. Keep previous raw captures
privately if needed. A successful capture expires after 60 seconds. Recapture
after ring changes or an observer restart. A stale capture remains inspectable
with its timestamp. A timed-out or unconfigured collector cannot establish
current membership. An observed membership state reports what the named node
saw during the capture window.

## Read and verify the evidence

`/api/distributed/v1/summary` and `/api/distributed/v1/evidence` add a versioned
`cassandra` section when the topology overlay is enabled. Configuration labels
the ledger's `LOCAL_SERIAL` conditional and reconciliation consistency and
`LOCAL_QUORUM` commit consistency. Observed RF comes from the captured schema.
Natural placement identifies intended replica endpoints for an exact key.
Availability, per-node mutation persistence and result blob availability each
require their own evidence.

Retain `cassandra.json` alongside the exact export. The verifier recomputes the
ring ID, composite key encoding, signed Murmur3 token, vnode placement and
freshness, and checks the exact captured file when supplied. For a nonempty
key, Cassandra maps the reserved minimum hash to the maximum signed token.
Token calculation and validation use the Python standard library. Legacy
exports remain readable. [Cassandra partitioner](https://github.com/apache/cassandra/blob/cassandra-5.0.9/src/java/org/apache/cassandra/dht/Murmur3Partitioner.java)

```text
python scripts/recompute_distributed.py export.json --cassandra-snapshot cassandra.json
```

To present fault records, an operator may install `cassandra-history.json`
using schema version 1 with up to four dated experiments. Each experiment
carries `name`, `captured_at`, `ring_id`, `placement_artifact`, SHA-256
`artifacts` keyed by filename, and up to 40 `trials`. Each trial identifies the
original workload, shard and intended replicas. Reachability is the measured
replica subset for that fault. The trial preserves the exact response class.
For a lost reply, a proposed mutation digest is distinct from the serial read
digest that later confirms an outcome. A historical capture can belong to a
different deployment and is presented separately from the active ring.

```text
python scripts/recompute_distributed.py export.json --cassandra-snapshot cassandra.json --cassandra-history-directory <private-archive>
```

The archive check verifies file digests and joins each trial to its original
exact-key placement. Inspect the original fault logs and serial reads to assess
the network, response and durability claims. Checksums and cross-checks establish
agreement between retained observations. Keep raw records and credentials on the
operator side. Cassandra behavior depends on the operation, consistency levels,
reachable replicas, and fault window.
