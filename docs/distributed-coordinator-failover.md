# Operator-controlled coordinator replacement

This opt-in preview applies to a fresh raw three-node durable batch with one
result store on Linux x86-64. It replaces the coordinator process on the original
Docker engine, with the original private state and Cassandra volumes. Grayscale
and the fixed 256 × 256 RGB pipeline use the same ownership contract. Existing
raw batches keep their current recovery workflow.

## Start a fresh fenced batch

Prepare a [raw batch project](distributed-batch.md#start-a-batch)
with a new batch ID, private certificates and the original input directory.
Append `compose.distributed.fenced.yaml` to the stock Compose files. For RGB,
also select `compose.rgb.batch.yaml` consistently for the coordinator and
workers. Set `TACHYRON_FENCED_HANDOFF` in the private deployment environment
file before starting. The value is the expected previous generation followed
by a colon and a new 32-character lowercase hexadecimal operation ID. For
first admission the previous generation is `0`. For example

```dotenv
TACHYRON_FENCED_HANDOFF=0:93532b991a844ce2894f8bc7f1069646
```

```sh
docker compose -p tachyron-fenced-a --env-file /private/fenced.env \
  -f compose.distributed.yaml -f compose.distributed.fenced.yaml \
  --profile distributed up -d --build
```

Record the generation, operation, and batch ID emitted by the coordinator after
recovery completes. Keep the Compose project, exact inputs and pipeline,
worker identities, and original volumes. A sealed volume with missing
Cassandra authority refuses restart. The lock and seal are bound to the
original mount placement, including its Linux device and inode. Copied state,
existing legacy volumes and opening the same batch through the legacy ledger
are refused.

## Replace the coordinator

1. Stop the original coordinator and verify the container has exited and is
   prevented from restarting. The opt-in coordinator handles SIGTERM by
   closing its listener and draining RPC handling without cancelling the
   batch. If it has already died, verify its stopped state. A competing
   coordinator cannot take the original volume lock while it is held.
2. Set a new `TACHYRON_FENCED_HANDOFF` value. Use the last confirmed active
   generation and a fresh operation ID. Save that exact value before
   recreating the coordinator. Keep every other selection unchanged.
3. Recreate only the coordinator with the same Compose prefix shown above
   and `up -d --no-deps coordinator`. Wait for the generation receipt and
   healthy listener, then start the existing workers with that same Compose
   selection. If a worker exited because its old session could no longer be
   verified, restart it so it registers with the replacement.
4. If a launch is interrupted or authority is unavailable, resume with the
   exact same request after Cassandra returns. A reserved operation reuses
   its exact audit record. A generation already activated cannot be started
   again. Once it is confirmed active and its process is stopped, start an
   explicit new request using that generation. Never edit the retained
   intent file or the Cassandra records. After 32 activations the preview
   refuses another handoff to bound audit history.

The coordinator binds the batch ID to the original input seal in Cassandra,
including an exclusion record for the legacy ledger. The new ledger stores the
owner, audit and up to 1,000 task rows in one partition per workload. Each
conditional task write checks the exact owner record and the exact prior task
revision together. Advance and audit insertion share a conditional batch.
The existing 16-shard ledger remains the default. A local-serial read
reconciles an uncertain operation before it may continue. Missing quorum,
conflicting observations and unexpected task revisions stop admission. The
preview has no performance qualification at the maximum task count.

A worker can receive a success receipt only after the authoritative terminal
update and verified result exposure. A receipt already sent by the old owner
can arrive later and still refers to that immutable committed output. A replay
under an old session is refused. The replacement verifies those committed
bytes before exposing them and retries unfinished work under fresh worker
sessions and claim fences.

## Qualification boundaries

Managed deployments, the fourth storage node, result mirrors, capacity
calibration, and stream coordinator handoff are outside this profile. The
JetStream ACK path has no production changes. Any future stream handoff must
stop pulls, quiesce the old consumer, and reconcile already-dispatched ACKs
against authoritative terminal rows and broker delivery state before the
replacement starts. Cassandra cannot revoke an ACK already sent to JetStream.

This profile covers process interruption with the original volumes and
authoritative Cassandra data intact. Cross-engine recovery, physical-host
loss, backing-device loss and physical power-loss durability require separate
qualification.
