# Bounded distributed telemetry retention

The batch and stream previews can keep an opt-in local history of the workload
state, confirmed task counts observed by the API, worker availability, broker
pending gauge, and the last paused backlog audit. Each record is historical.
The existing evidence export remains the window for task transitions, latency
intervals, and detailed diagnostics.

## Enable history

History is disabled by default. Set `TACHYRON_DISTRIBUTED_RETENTION_DIR` on the
distributed API service to the absolute path of a dedicated persistent ext4
mount. For a container, bind the root of that mount into the API container and
set the variable to the container path. Keep the mount private to the service
user, which is UID 10001 in the supplied images. The standard launcher selection
continues to start without history.

Provide a separate, size-limited block device with at most 128 MiB of total
capacity and at least 16 MiB of usable filesystem space. A fully allocated local
ext4 backing file can supply that device. Reserve its space before mounting it,
and keep its discard behavior disabled to preserve that allocation. The
storage proof used a 32 MiB file, a Linux loop device, and an ext4 filesystem
formatted through the device with `nodiscard`. The service verified the exact
mounted device capacity as UID 10001. The SQLite journal and an auxiliary
write both shared the same device budget, and committed data survived device
detach and remount.
[Persistent-cap proof](https://github.com/Yoruxyv/tachyron/actions/runs/48268961353)

The service verifies a whole ext4 mount and its block-device size. It checks
that the filesystem is separate from workload state, API data, deployment
configuration, credentials, and all configured inputs. The retention mount
and each protected path must be disjoint in both directions. If the mount or
verified deployment identity is unavailable, the history endpoint reports the
failure while the live API continues. Keep the service stopped while moving or
administering the retention filesystem.

## Storage and time

One background sampler copies a bounded view every 30 seconds. The underlying
sources keep their capture times and coverage. A stale or missing value stays
unavailable. Broker pending is a gauge, and observed task counts describe the
current observation scope. Worker session status describes freshness at the
historical sample time. A stale or unconfirmed session has no busy value, and
its source timestamp records the worker capture before publication. A sample
does not establish throughput or a continuous event log.

SQLite commits observations, sequence numbers, and eviction metadata in one
transaction. The store retains at most 14 days of observations, subject to
earlier size eviction. Idle maintenance prunes expired records even when no
workload is admitted. A history read commits any newly applied expiry cutoff
before returning filtered results. The cutoff survives a restart before idle
pruning has removed those rows. Deleted rows release database pages for reuse.
The separate block device enforces the peak allocation across the database,
journals, and auxiliary files.

Each observer scope has monotonic elapsed offsets and UTC capture labels. The
retention clock advances through wall-clock steps backwards while the process
is running and starts at or above the persisted watermark after restart.
Across a restart, UTC labels provide approximate alignment. An unclean prior
scope records an unknown tail. A known number of skipped captures is carried
on the next committed sample or clean scope end. Intermediate changes between
samples fall outside the capture cadence. This is process interruption
recovery. Host and storage interruption durability remains tracked in
[#122](https://github.com/Yoruxyv/tachyron/issues/122).

## Read a historical page

Use `GET /api/distributed/v1/history` with the same local request checks and
operator bearer as the [distributed workload routes](distributed-observability.md#version-1-http-contract).
The response is version 1 with `kind: historical`, a deployment ID, profile,
store ID, committed observations, and the durable eviction watermark and
counts. The default page holds at most 32 records. For the next page, use
`after` with the last sequence and pass the response's `store_id`. An eviction
can advance the start of a later page. The route returns `404` when retention
is disabled and `503` for an unavailable or busy store.

Saved history describes earlier observations. The live dashboard, Prometheus
endpoint, verified results, and existing evidence export continue to use their
current sources and schemas.
