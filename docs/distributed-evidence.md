# Distributed evidence identity

This contract applies to the optional batch and stream API. The D5 observation
windows and verified PNG route remain the sources for the actual measurements.

## Deployment and observer identity

The deployment ID is an opaque random UUID persisted in the configured private
state volume under a profile-specific marker. A batch and a stream are distinct
deployments even if their configuration uses the same service names. A retained
volume recovers the same ID across application restart and container recreation.
A fresh volume gets a new ID. Creating the marker takes the existing volume
ownership lock and uses atomic durable publication. An unreadable, incompatible
or contested marker leaves deployment provenance unavailable. Older installations
get their ID on first successful access to this feature's initializer. A volume
copy used as a new deployment must omit the marker. Restoring a volume in place
preserves its identity and has the same single-owner requirement as workload
recovery.

The process scope is the D5 observation clock ID, generated once for each API
preview lifetime. It changes even when Docker restarts the process in the same
container. For current evidence, match the deployment ID, profile and observer
scope against an authenticated online response. A saved export is historical.
Service resource files from D5 have their own measured cgroup lifetime. The current
API cannot independently confirm that lifetime against Docker, so the new contract
does not provide current service-lifetime evidence from those files. Privileged
runtime observation stays on the operator side.

## Cassandra partition routing

Use a prepared read against `tachyron_batch.task_v1` with both partition binds
in schema order. `batch_id` is the actual canonical 32-character workload text
and `shard` is the CQL integer `ordinal % 16`. The clustering `ordinal` selects
a row and does not belong to the routing key. Use the pinned driver's bound
`routing_key`, which packs each typed component with a two-byte big-endian
length and a zero end-of-component marker. Never hash the textual key or pass
the driver's packed bytes as a `nodetool` string.

Independently query Cassandra 5.0.9 with `token(batch_id, shard)` on the same
partition and use `nodetool getendpoints tachyron_batch task_v1 <batch_id>:<shard>`.
The latter takes Cassandra's composite text representation for this schema.
Compare the server token with the driver's Murmur3 token and the endpoint set
with the driver's RF3 natural placement. Capture the full partitioner, keyspace
replication, token ownership and member identities (host ID, endpoint, DC and
rack) from the same stable ring before and after. Pin the reads of `system.local`
and `system.peers_v2` to the same node and join endpoint aliases via host ID.
Withhold verified placement if
metadata is incomplete, ring fingerprints disagree or the two paths disagree.
Natural placement identifies intended replicas at capture time. Persisted mutations,
availability and physical failure domains require different evidence.

- [Pinned driver routing-key encoding](https://github.com/apache/cassandra-python-driver/blob/3.30.1/cassandra/query.py)
- [Cassandra server key parsing and replica selection](https://github.com/apache/cassandra/blob/cassandra-5.0.9/src/java/org/apache/cassandra/service/StorageService.java)
- [Cassandra 5.0 endpoint command](https://cassandra.apache.org/doc/stable/cassandra/managing/tools/nodetool/getendpoints.html)

## Durable correlation and time

Join task records by deployment, profile, durable workload ID and ordinal.
Compare Cassandra revisions and attempts within that task. The persisted owner
boot identifies the fenced ownership window and can legitimately be an older
owner on a terminal row recovered by a new observer. A D5 transition's `boot`
identifies the acting durable coordinator and `previous_owner_boot` names the
previous owner. The outer observer scope owns the elapsed offsets.

Order confirmed revisions across boots without subtracting those offsets. UTC
labels align records for inspection and carry wall-clock uncertainty. Measuring
across boots requires a continuous external observer clock or explicit bounds.
Unconfirmed reads cannot establish a new revision, outcome or ownership change.
A confirmed result digest is a ledger reference. Successful download checks the
stored bytes, and an independent verifier separately establishes decoded parity.

## Read and export contract

`GET /api/distributed/v1/diagnostics` uses the existing operator authorization and
returns provenance schema version 1. `GET /api/distributed/v1/evidence` keeps its
version 1 data and includes the same shape under `provenance`. This is an
additive field. Existing evidence without it stays readable. Diagnostics are
sampled from the existing observer under its lock and use no external sources.
Each source describes the coverage of its corresponding D5 data.

| Source          | D5 data and interpretation                                                                       |
| --------------- | ------------------------------------------------------------------------------------------------ |
| Configuration   | Operator-selected mode and enrolled workers. Configuration has no sample age.                    |
| Ledger          | Confirmed task rows, bounded batch roster or partial stream observation.                         |
| Workers         | Bounded authenticated session samples. Individual worker status and contact age remain separate. |
| Broker          | Observed JetStream counters, scoped to transport.                                                |
| Logical backlog | Historical paused audit at its saved watermark, with explicit coverage.                          |
| Node resources  | Legacy cgroup readings have sample times. Current service lifetime is unavailable.               |

Status and freshness are independent. A stale runtime observation retains its
capture timestamp. Freshness describes the sample window and is no guarantee of
ongoing availability. Runtime aging reuses the D5 observer's monotonic clock.
The authenticated clock and scope are the reference for current observations.
Neither a broker transport count nor an unverified result reference establishes
terminal integrity. No historical or caller-supplied data can enter the live API.

Run `python scripts/recompute_distributed.py export.json` to validate the
optional provenance and recompute the D5 summary from its raw rows. Add
`--reference diagnostics.json` to compare deployment, profile and observer scope
with a separately acquired diagnostics response. This check establishes identity
agreement for saved captures, with freshness reported at capture. It does not
authenticate files on disk or promote saved captures to current observations.
The verifier checks that source metadata agrees with the deployment binding
and the corresponding D5 fields, including ledger freshness, worker sample
presence, broker availability and the historical audit timestamp. This check
also runs without a diagnostics reference.
