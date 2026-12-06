# Observed distributed topology

The optional topology overlay supports the existing single-project Linux
Compose batch and stream previews. The dashboard shows the profile's configured
roles and separately reports containers found in the selected project. Shared
Docker network membership describes infrastructure as captured. Authenticated
worker registration and completed task rows come from the coordinator.

## Operator setup

Use a dedicated private directory for the topology snapshot. Set
`TACHYRON_TOPOLOGY_DIR` to that absolute directory, then add
`compose.topology.batch.yaml` or `compose.topology.stream.yaml` after the usual
deployment and observability files. Supply the project name with `-p`. Build and
start using the existing deployment instructions. No extra profile is required
on the dashboard. The backend mounts only the snapshot directory read-only.
On Linux, give the container's UID 10001 read and traverse access to this
dedicated directory while keeping directory writes under the operator's control.

Run one capture from the operator machine with its existing Docker CLI access.

```text
python scripts/collect_distributed_topology.py --project example-batch --profile batch --directory <private-snapshot-directory>
```

Select `stream` with the stream overlay. Capture manually when the topology has
changed or when investigating a service. Space routine captures by at least
15 seconds. The collector timeboxes Docker calls to ten seconds and publishes
one atomic snapshot up to 32 KiB after checking that container metadata and the
authenticated API scope stayed stable. Its fixed in-container reads retrieve the
API's deployment and observer IDs, PID 1 lifetime stamps for cgroup producers,
and worker registration markers when available. Keep logs, credentials and raw
Docker inspection separate from this directory. Only the operator's CLI has
Docker privileges. [Docker inspect reference](https://docs.docker.com/reference/cli/docker/inspect/)

## Reading the dashboard

- The authenticated D5 summary and evidence carry an additive `topology` object
  when the overlay is enabled. It names the observer, deployment and the
  capture time. The dashboard uses its existing two-second summary polling.
  A capture ages out after 30 seconds. A wrong deployment, project or observer
  yields a conflict and hides its service data. Missing or inaccessible
  collection leaves configured services visible. Stopped services and absent
  containers have distinct states. Multiple containers for a service are
  conflicting in these fixed-size preview profiles.
- A changed Docker ID marks a replacement. A changed Docker start time on the
  same ID marks a restart. These labels compare two captures from one observer
  scope. After restart of the API, collect again to bind its new observer.
- A worker match requires a fresh coordinator session and the exact accepted
  registration incarnation read from that service's container. A stopped or
  unreachable worker, an absent registration marker and a stale observer have
  distinct evidence from a matching session. Offered slots belong to the
  authenticated session. Successful rows count the displayed ledger window
  (up to 32 rows). A match describes recent authenticated participation. The
  Docker running state describes only the container.
- Resource samples are usable for current topology only when Docker observed a
  running container and the sample's container hostname, kernel boot ID and
  PID 1 start ticks agree with the captured lifetime. A new process or container
  might have a fresh memory gauge while CPU remains unavailable until two valid
  counters agree. A retained sample from another lifetime is withheld. Raw D5
  cgroup evidence remains readable with its original schema; without the
  overlay, its container lifetime is explicitly unverified.

To independently check a capture, compare running and stopped services against
`docker compose -p <project> ps --all` and selected `docker inspect` data for the
captured IDs. Compare each worker marker with the coordinator's `workers`
incarnation and contact observation, and compare successful rows with the
ledger rows in the same summary. For a storage or broker reading, check the
captured lifetime against the current raw cgroup record in the D5 export. The
snapshot is an operator observation over a bounded window. Record a fresh
capture after an independently performed restart or recreation.

## Recomputing an evidence export

Save the dashboard's distributed evidence export and an exact copy of the
operator's `snapshot.json` before taking another capture. Keep both in private
evidence storage. The export records the SHA-256 of the bounded snapshot bytes
and the wall time at which the API evaluated freshness. If the verifier reports a
digest mismatch, retrieve the matching capture or collect and export again.

```text
python scripts/recompute_distributed.py export.json --topology-snapshot snapshot.json
```

For topology-enabled exports, `d5_measurements_verified` reports the D5
recomputation. `topology_verification` reports the checks separately. It compares
scope and successful task counts with the same export and checks freshness at
evaluation time when recorded. `operator_snapshot: consistent` means the supplied
capture agrees with the projected service rows, worker session links and resource
lifetime attribution. Without a matching capture, visible topology shows
`reference_required`. Unavailable or conflicting data remains `withheld`. Older
topology exports may lack the evaluation time or digest. Older D6 and D6.1-A
exports without topology keep their original verification output.

The digest identifies the exact bytes used by the API. Docker claims still rely
on the retained operator capture. To establish them independently of that
capture, retain separate Docker observations. Keep the previous capture as well
when independently verifying restart or replacement labels.

The same private directory can carry optional [Cassandra ring and exact-key
placement diagnostics](cassandra-diagnostics.md).
