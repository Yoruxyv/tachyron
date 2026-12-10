# Durable distributed batch execution

Use the separate Compose configuration to run one sealed grayscale batch with two
authenticated workers and Cassandra task storage. The supported preview runtime is
Linux x86-64 with Python 3.13 in the supplied images. The
[standalone Compose deployment](docker.md) has its own services and data.

## First run with the deployment launcher

Use a local Linux x86-64 Docker engine with Docker Engine 28 or newer and the
Compose v2 plugin. Run these commands from the checkout with Python 3.11 or
newer and `uv` available. On a Linux host, install `setfacl` if your user differs
from container UID 10001. Ensure UID 10001 can read the original dataset and
traverse its directories. The launcher uses that dataset in place. Use a
separate, owner-controlled parent for private settings outside the checkout
and dataset. Free loopback port 8000 before starting.
[Host and permission requirements](deployment-launcher.md#credentials-and-permissions)

1. Create the two example images or use your own small PNG/JPEG dataset.
   Keep the files available and unchanged for recovery.
   [Create the two-image example](processing.md#reproducible-example)
2. In a fresh shell, select the local Docker context. The example uses the three-node batch profile with
   observability. Adjust `private` to a fresh child of your private directory.
   Set `project` to a fresh name if `batch-first` is already in use.
   [Preflight requirements](deployment-preflight.md)

   ```sh
   project=batch-first
   private="$HOME/.local/share/tachyron/$project"
   dataset="$PWD/datasets/example"
   uv run --locked --project apps/server --extra dev python -m scripts.compose_launch prepare \
     --mode batch --project "$project" --config-dir "$private" --input "$dataset"
   python -m scripts.compose_preflight --mode batch --project "$project" \
     --observability --env-file "$private/compose.env"
   ```

3. Review the preflight warnings and resolve any blockers. Start the same
   selection. Startup repeats preflight and verifies dashboard access.

   ```sh
   uv run --locked --project apps/server --extra dev python -m scripts.compose_launch start \
     --mode batch --project "$project" --config-dir "$private"
   ```

4. Open the running deployment with the same launcher selection. For older
   dashboard or API images, open [the dashboard](http://127.0.0.1:8000),
   choose **Distributed**, and enter `operator.token` from the private
   directory. After refreshing the tab, rerun the command or unlock manually.
   [Launcher access and compatibility](deployment-launcher.md#open-the-managed-dashboard)

   ```sh
   uv run --locked --project apps/server --extra dev python -m scripts.compose_launch open-dashboard \
     --mode batch --project "$project" --config-dir "$private"
   ```

   In **Overview**, select **Start or resume batch** to admit the configured
   dataset. Check the workload and ledger state after the request is accepted.

5. In **Workers & RPC**, open **Worker readings and RPC measurements**. The
   stock pair is `worker1` and `worker2`. During the run, look for current
   **Registered** or **Busy** sessions. For a batch that finishes between
   polls, use the worker recorded on each task row as evidence of participation.
6. Return to **Overview** and wait for `completed`. In **Workload outcomes**,
   the example should show two committed successes, zero queued and active
   tasks, and zero failures, exhaustions or cancellations. In **Observed task
   outcomes**, choose **Verify and download** for a `succeeded` row. The API
   checks the committed bytes. Open the result and confirm a 256 × 256
   grayscale PNG from `resize-grayscale-v1`.
   [Authenticated result endpoint](distributed-observability.md#version-1-http-contract)

Stop the owned deployment after checking the result. Reuse the same flags for
status and same-volume resume.

```sh
uv run --locked --project apps/server --extra dev python -m scripts.compose_launch stop \
  --mode batch --project "$project" --config-dir "$private"
uv run --locked --project apps/server --extra dev python -m scripts.compose_launch status \
  --mode batch --project "$project" --config-dir "$private"
uv run --locked --project apps/server --extra dev python -m scripts.compose_launch resume \
  --mode batch --project "$project" --config-dir "$private"
```

Keep the same checkout, Docker engine, project, private directory, and named
volumes. After resuming a batch interrupted by deployment stop, use **Start or
resume batch** again in the dashboard to recover the sealed workload. **Cancel
batch** records a cancellation intent. Use launcher `stop` to stop the owned
services while retaining state.
[Lifecycle and recovery](deployment-launcher.md#inspect-stop-resume-and-restart)

## Start a batch

For fixed-size color output on a fresh raw project, see
[distributed RGB processing](distributed-rgb.md).

Prepare a dataset directory and a TLS directory outside the checkout. Keep the
dataset separate from the coordinator's state volume. Use a
private CA and a distinct leaf certificate and key per service. The coordinator
certificate needs a DNS SAN for `coordinator`. Each of `coordinator`, `worker1`
and `worker2` needs its own directory with `ca.pem`, `cert.pem` and `key.pem`.
Place `allow.json` in the coordinator directory with a JSON object mapping
`worker1` and `worker2` to their respective lowercase leaf DER SHA-256
fingerprints. Each container mounts only its own TLS directory. Make its files
readable by container UID 10001. Keep the CA signing key outside the mounts.

Set `TACHYRON_BATCH_ID` to a new UUID, `TACHYRON_BATCH_INPUT` to the absolute
dataset directory, and `TACHYRON_BATCH_TLS` to the absolute TLS parent directory.
Choose a fresh Compose project name for each new batch and retain the project
name, the UUID and all volumes when resuming that batch.

```sh
docker compose -p tachyron-batch-a -f compose.distributed.yaml --profile distributed up -d --build
docker compose -p tachyron-batch-a -f compose.distributed.yaml --profile distributed logs -f coordinator
```

The storage and worker networks are private. The preview trusts services and
administrators on the storage network. Cassandra CQL is used on that private
network. Worker traffic uses pinned client identities and mTLS. The coordinator
emits a JSON path-to-outcome report. Check its exit status with
`docker compose -p tachyron-batch-a -f compose.distributed.yaml --profile distributed ps -a`.
After a healthy run, copy the verified outputs from the named volume.

```sh
docker compose -p tachyron-batch-a -f compose.distributed.yaml --profile distributed cp coordinator:/state/results ./results
```

For an optional estimate of the configured roster's capacity, see
[durable batch capacity calibration](distributed-worker-calibration.md).

The default transform is 256 × 256 grayscale PNG. The initial snapshot holds up
to 1,000 inputs at a combined compressed limit of 512 MiB and a per-file limit
of 32 MiB. The result spool has its own 512 MiB budget, including active
reservations. Each enrolled worker offers one contained spawn slot. The
coordinator accepts up to eight enrolled workers and dispatches ready tasks in
FIFO order. Heartbeats use a 12-second renewable lease with a 90-second attempt
ceiling and up to three attempts per task. These are preview policy settings.

Three Cassandra nodes have separate identities and named volumes in one logical
data center. Each storage container is capped at 1,750 MiB and 1.5 CPUs. The
coordinator and each worker are capped at 512 MiB and one CPU. The
`storage-fourth` profile adds a fourth logical storage identity. Start it only
after the three-node cluster is healthy and check available host resources first.

## Opt in to a second result store

Use a fresh raw three-node batch project with local Linux x86-64 Docker.
Add the result-replica overlay after the base file. For RGB, also append
[`compose.rgb.batch.yaml`](distributed-rgb.md#select-rgb-for-a-fresh-project).
Keep the same Compose files, project, and environment on recovery.

```sh
docker compose -p tachyron-replicated-a --env-file /private/batch.env \
  -f compose.distributed.yaml -f compose.distributed.result-replica.yaml \
  --profile distributed up -d --build
```

The coordinator verifies separately mounted private directories for `state`
and `result-replica`. The new workload seal binds the mirror to the retained
placement. Existing single-copy seals retain their normal workflow. Adding or
removing the overlay for an already sealed workload causes startup refusal.
Keep both original volumes and the same replica-capable revision through
recovery. This opt-in covers raw batch. Managed deployments and stream retain
their existing single-copy configuration.

A successful terminal transition requires two synced, digest-verified copies
of the same candidate for the current fenced attempt. Cassandra confirms the
task before the coordinator exposes its filename under `/state/results`.
The mirror stays private to the coordinator. The workload spool limit applies
to each copy, so budget up to twice the existing result bytes across the two
volumes. The existing per-workload file and attempt limits still apply.

If a write fails, inspect both original mounts and restore their availability
before restarting the same coordinator. After a complete authoritative read
of Cassandra, restart reconciles retained candidates. It can repair one
missing or damaged copy using the other verified copy and reconstruct the
result alias. If both copies are unverifiable, both original mounts cannot
be opened, or Cassandra cannot establish authority, startup refuses. Preserve
the original state and investigate the missing bytes before retrying. Perform
repair through the original coordinator's exclusive locks.

For a replicated workload, use the same Compose selection with `run --rm
--no-deps -T coordinator replicated-result --state=/state --batch-id "$id"
--cassandra=db1 --cassandra=db2 --cassandra=db3 --ordinal 0` after the original
coordinator exits. Write stdout to a temporary file and keep it only when the
command succeeds. It reads the authoritative task and verifies the exact
returned PNG against the committed size and SHA-256, using either safe copy.
This operation does not repair files or admit new work.

These are two logical stores. The supported failure scope is a damaged or
missing result copy, a refused storage write, or process interruption on one
Docker host. Physical disk and host redundancy, power-loss durability,
coordinator failover, and distributed restore remain unqualified.

## Recover or cancel

New raw three-node batches may opt into [operator-controlled coordinator replacement](distributed-coordinator-failover.md) on the original engine and volumes. Existing batches use the recovery procedure below.

Run the same Compose command with the same project, UUID and retained volumes
after an abrupt coordinator stop. The sealed manifest supplies the input bytes
and transform on restart. The standalone CLI for the same mode is
`python -m tachyron.remote distributed-coordinator` with the optional
`tachyron[distributed]` dependencies. Its `--help` lists connection, TLS and
volume arguments. Use `--input` for initial admission and omit it for a
direct CLI restart.

A successful resume requires the original private local volume and reachable
Cassandra quorum. The coordinator holds a kernel flock for the volume lifetime.
The volume must support flock, hard links, atomic rename and file and directory
fsync. A live owner, a different sealed volume for the same UUID, an admitted
task missing from Cassandra, or a missing or corrupt committed blob causes an
explicit failure. A restored clone running concurrently is outside the
exclusive-volume model. Keep retained volumes and fix the underlying integrity
or availability problem before retrying. Recovery checks the committed roster
before recreating missing result links. Repeated success acknowledgements also
check the retained candidate and its visible result.

SIGTERM and the configured run timeout write a durable cancellation intent.
Recovery finishes cancellation if the coordinator stops before all pending
transitions complete. An abrupt process kill without that intent leaves
nonterminal work eligible for recovery. A worker from the previous boot must
register again. The old session cannot renew or submit an output.

## Ownership and crash windows

Cassandra uses NetworkTopologyStrategy with RF3 in `datacenter1` and batch
commit-log synchronization in Compose. The schema is versioned as
`tachyron_batch.batch_v1` and `tachyron_batch.task_v1`. A stable UUID and the
ordered input manifest identify the workload. Each ordinal maps to one of
16 task partitions. Recovery reads only the known partitions, with a
64-row limit per read. The sealed manifest determines the expected roster.

Conditional writes use `LOCAL_SERIAL` for Paxos and `LOCAL_QUORUM` for commit.
A separate `LOCAL_SERIAL` read resolves a failed or missing conditional reply.
The exact transition can be retried while the authoritative row still matches
the prior revision. A conflicting or unavailable result stops dispatch with
explicit uncertainty. A terminal reference names a verified, immutable
candidate that was synced before the ledger transition.

| Transition or interruption                          | Decision                                                                                                                          |
| --------------------------------------------------- | --------------------------------------------------------------------------------------------------------------------------------- |
| Seal durable, roster incomplete                     | Resume bounded idempotent admission before opening the listener.                                                                  |
| Empty input                                         | Account for it as `image_failed` without dispatch.                                                                                |
| Ready task claimed                                  | Compare the whole prior revision. Persist the new attempt, fence, worker identity and incarnation, session, and coordinator boot. |
| Active heartbeat                                    | Compare the current owner and revision. Extend the lease within the attempt ceiling.                                              |
| Lease expires or worker reports a retryable failure | Fence the old attempt and requeue at the tail or record exhaustion.                                                               |
| Cancellation or completion race                     | Serialize the coordinator transition and compare the authoritative prior revision. The terminal winner is immutable.              |
| Candidate synced, terminal transition unresolved    | Keep the private candidate and stop. On recovery, reconcile the ledger before cleaning orphan files or exposing a result.         |
| Terminal transition committed, output alias absent  | Verify the candidate, relink the result and sync its directory.                                                                   |
| Missing or corrupt committed blob                   | Stop with an integrity error and retain the terminal row.                                                                         |
| Coordinator process dies                            | Reacquire the same volume lock, serial-read the bounded roster and fence all previously active attempts before dispatch.          |

The terminal-state invariant covers visibility of at most one outcome per task.
A task can execute multiple times. Cassandra replicates task metadata. Input
and result blobs remain in the coordinator volume. The preview covers
same-volume process restart and selected quorum faults in the lab. Physical
failure domains, whole-cluster availability, power-loss behavior, and the
physical LAN require separate evidence.
