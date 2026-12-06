# Distributed task ownership and recovery

The distributed dashboard loads **Task ownership and recovery** on demand. The
authenticated, same-origin `GET /api/distributed/v1/recovery` reads an in-memory
window. It does not contact Cassandra, Docker, or JetStream. Use the task filter
to follow a workload ID and ordinal through assignment, retry and commit.
Assignment records an issued lease. Worker contact age describes the last
authenticated contact. Only an observed lease expiry or an explicit worker
failure establishes that retry cause. The dashboard cannot determine that an
unreachable worker was physically disconnected.

## Scope and replay

- A task stays identifiable by deployment, profile, workload and ordinal across
  restarts. Each confirmed change advances the Cassandra revision by one.
  Claims advance the attempt number. The workload ID, ordinal and attempt form
  the non-secret attempt identifier. The RPC session and fence remain private.
- `boot` identifies the acting durable coordinator. `previous_owner_boot` and
  `owner_boot` describe the ledger owner before and after a transition. A
  recovered active task records the prior owner boot even when the original
  assignment belongs to a discarded process window. A recovered terminal row
  can retain the previous owner without any new transition. Clock offsets use
  the enclosing `clock_scope` only. Recorded lease UTC times carry wall clock
  uncertainty and are unsuitable for computing durations across boots.
- The transition window holds up to 256 confirmed changes. The refusal window
  holds up to 48 authenticated stale-owner upload refusals. Each reports how many
  records were omitted. The interactive read includes up to 96 changes, 24
  refusals, 32 last observed ledger rows, and a task filter. All retained records are
  available in the full evidence export. An empty window or missing revision
  cannot establish that a prior claim or refusal did not occur.
- `FAILED_PRECONDITION` is recorded only from the known upload's stale claim at
  reservation or publication. Unauthorized requests and unknown sessions are
  deliberately uncorrelated. A confirmed result revision proves Cassandra
  committed the reference. Use the existing verified download to check the bytes
  and an independent decoder to establish pixel parity.
- Stale or indeterminate ledger status means current authoritative confirmation
  is unavailable. The displayed revisions document past confirmed changes. A new
  observer starts a new window. Retain exports for historical correlation; the
  dashboard never promotes them to current state.

## Verify a retained experiment

Keep the evidence export, fault command and independent reads in private evidence
storage. Use `LOCAL_SERIAL` for the selected task keys in Cassandra and retain
the sanitized references from the experiment. Remove fencing tokens, sessions
and other credentials before sharing. A minimal reference contains `version: 1`,
`deployment_id`, `profile`, `consistency: "LOCAL_SERIAL"`, and `rows` containing
`workload`, `ordinal`, `revision`, `state`, `attempt`, `worker`, `owner_boot`,
`incarnation` and `digest` from the independent read. An optional `rpc_refusals`
list contains `workload`, `ordinal`, `attempt`, `worker` and the observed gRPC
`status` for each independently recorded probe.

```text
python scripts/recompute_distributed.py export.json --recovery-reference operator-reference.json
```

The verifier distinguishes internal consistency from independently matched
revisions and RPC outcomes. A latest serial read can corroborate an exact
revision. Intermediate revisions without their own independent read remain
observer evidence. The optional reference is limited to 256 KiB. Legacy
exports and their checks remain compatible. Privileged Docker fault injection
and direct Cassandra reads stay outside the dashboard.

Add `--previous-recovery earlier-export.json` to match active-owner predecessors
across two observer scopes. This compares deployment, task, revision, attempt,
and owner identity without subtracting timestamps. This joins the two saved
exports. Verify the earlier export with its own serial reference for independent
corroboration of its predecessor rows.
