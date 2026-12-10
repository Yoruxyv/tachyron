# Coordinated distributed backup and recovery

Use this offline handoff for launcher-owned stock raw three-node batch or
single-broker, single-slot stream on native Linux x86-64. The source and
destination must use the same Docker engine and checkout revision. Each gets
its own private Compose project and Cassandra replica identities. The
[standalone backup and restore](deployment-launcher.md) commands retain
their existing contract.

Prepare and run the source with the usual launcher commands, adding
`--raw` and selecting `--mode batch` or `--mode stream`. The raw launcher
uses the stock Compose model. It creates the stock stream producer and
operator containers as stopped ownership anchors, then starts only the
runtime services. Use the ordinary authenticated stream one-offs to offer or
inspect work. Other project and engine administrators are trusted. Direct
Docker commands that start old resources bypass the supported launcher
authority and must stay outside an active handoff.

## Cut and retire

1. Stop accepting new work. Let a batch finish all admitted tasks. For stream,
   pause the consumer and workers after any dispatched ACK settles and
   finish all producer and operator one-offs. Retained, undelivered ingress
   is allowed. The preview requires a bounded broker window and matching
   retained records for accepted outbox receipts.
2. Stop the owned project with launcher `stop --raw`. Run
   `capture-distributed` with the original project and bundle, a fresh
   owner-private archive path, and the unused destination project name.
   The capture holds source startup. It briefly starts only the private
   storage dependencies, verifies exact Cassandra rows and file digests,
   and stops those dependencies before copying application volumes.
3. Retain the emitted manifest SHA-256. Run `retire-distributed` with the
   original project, bundle and archive. The launcher verifies the exact
   receipt, disables automatic restart for its stopped containers, and
   retains every original volume. The committed retirement holds that
   source permanently. The archive does not grant ownership.

```sh
uv run --locked --project apps/server python -m scripts.compose_launch capture-distributed \
  --mode batch --project original --config-dir /private/original \
  --archive /private/batch-cut --destination replacement
uv run --locked --project apps/server python -m scripts.compose_launch retire-distributed \
  --mode batch --project original --config-dir /private/original \
  --archive /private/batch-cut
```

## Restore and activate

Use the recorded destination project, a new private bundle path, and a
separate input path for provisioning. The archived batch identity is
retained. The destination gets fresh worker certificates and broker
credentials. Credentials and original Cassandra system directories are
excluded from the archive. The destination RF3 ring must start empty and
have distinct replica IDs.

```sh
uv run --locked --project apps/server python -m scripts.compose_launch restore-distributed \
  --mode batch --project replacement --config-dir /private/replacement \
  --archive /private/batch-cut --input /private/input
uv run --locked --project apps/server python -m scripts.compose_launch activate-distributed \
  --mode batch --project replacement --config-dir /private/replacement \
  --archive /private/batch-cut
uv run --locked --project apps/server python -m scripts.compose_launch resume --raw \
  --mode batch --project replacement --config-dir /private/replacement
```

Restore verifies the full archive before creating Docker resources. It
imports the exact logical Cassandra roster, verifies the sealed inputs and
committed bytes, and refuses exposed results without a successful task.
For stream, it also compares the broker checkpoint and outbox against the
source cut. Activation commits the one protected authority record and leaves
the restored project stopped.
Resuming a restored terminal batch starts only its Cassandra replicas for
inspection. Its coordinator and workers stay stopped because the archive
contains no runnable tasks.
For stream, reconcile retained deliveries and retry an indeterminate
producer receipt using the same staged identity and bytes before admitting
new work. A confirmed receipt stays attached to its original sequence.
An indeterminate receipt remains uncertain until the stock producer
confirms an offer.

## Interruptions and boundaries

An incomplete capture has no usable manifest or release. Keep the partial
archive for inspection and restart capture with a fresh archive directory
and the same source and target. Retirement can be retried against the exact
stopped source. A pending restore cannot resume. Once Docker resources
were bound to the pending receipt, `restore-distributed --discard-partial`
may explicitly dispose and recreate only that verified partial destination.
An ambiguous early resource creation or cleanup without a complete binding
requires operator inspection. It stays pending rather than deleting
unverified resources. Rerun activation after an uncertain reply for the
same destination, archive, and stopped resources.

A process interruption can leave the launcher operation lock. Follow the
[abandoned lock procedure](deployment-launcher.md#inspect-interrupted-startup-or-restore).
The launcher requires the protected ownership directory and its authority
records to remain intact throughout the handoff and afterward. If any record
is lost or changed outside the launcher, keep both projects stopped. Arbitrary
record deletion and administrative bypass can go undetected. Older launchers
cannot enforce the new records and are outside the handoff contract.

This preview qualifies an offline move from a reachable, retired source.
It requires one trusted local authority and the original Docker engine.
Physical-host loss, power-loss durability, cross-engine recovery, active
batch capture, and clustered or concurrent stream profiles require separate
qualification.
