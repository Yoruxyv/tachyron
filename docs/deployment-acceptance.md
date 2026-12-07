# Compose deployment acceptance

Live evidence applies to the named revision, operating environment, and exact
Compose selection. The [preflight guide](deployment-preflight.md) lists the
supported selections and explains the limits of a render or preflight result.

| Mode and exact stock selection                                                                                                                       | Live result                                                                                                                                                                                                                                                                                |
| ---------------------------------------------------------------------------------------------------------------------------------------------------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------ |
| Standalone, `compose.yaml`, no profile                                                                                                               | Fresh startup, status, stop, resume, restart, recovery from an interrupted resume, and retained history and output parity. [Standalone lifecycle run](https://github.com/Yoruxyv/tachyron/actions/runs/47808143377)                                                                        |
| Batch, `compose.distributed.yaml` + `compose.observability.batch.yaml` + `compose.topology.batch.yaml`, profile `distributed`, three Cassandra nodes | Authenticated explicit workload admission, retained identities, stop/resume/restart, authoritative ledger recovery, and committed output parity. [Batch and stream lifecycle run](https://github.com/Yoruxyv/tachyron/actions/runs/47802243491)                                            |
| Stream, `compose.stream.yaml` + `compose.observability.stream.yaml` + `compose.topology.stream.yaml`, profile `stream`, three Cassandra nodes        | Authenticated explicit workload admission, retained identities, stop/resume/restart, broker and ledger reconciliation at the observed watermark, and committed output parity. [Batch and stream lifecycle run](https://github.com/Yoruxyv/tachyron/actions/runs/47802243491)               |
| Standalone restore, `compose.yaml`, no profile                                                                                                       | Clean managed stop, private backup and offline verification, refusal cases, fresh-project restore on the same engine, explicit resume, and retained catalog, history, receipts, and output parity. [Standalone recovery run](https://github.com/Yoruxyv/tachyron/actions/runs/47829451842) |

The lifecycle runs used revision `60be9afd067c9de4df3da001ffb28c4f0aa97103`.
The batch and stream modes passed in their shared run. The standalone interruption
probe in that run was inconclusive and passed in the separate standalone run.
The recovery run used revision `4c8877ecf4791553ee6381505e13f4272077822c`.
Standalone creates two project bridges. A same-engine restore alongside a
retained source needs two more for the fresh destination. Batch with topology
uses four bridges and stream with topology uses five. The recovery run prechecked
four simultaneous default bridge allocations. The batch and stream lifecycle
runner prechecked five before running the modes sequentially.

The preflight matrix also covered standalone and these alternate combinations
through Compose rendering and read-only checks. [Preflight validation](https://github.com/Yoruxyv/tachyron/pull/78)

- Batch base, batch with observability, and batch with observability and topology,
  each with both three nodes and the `storage-fourth` profile. The stock live
  lifecycle row above covers the three-node topology selection.
- Stream base, stream with observability, and stream with observability and
  topology. The stock live lifecycle row above covers the topology selection.

Earlier application experiments ran `compose.distributed.yaml` with the
`distributed` profile and `compose.stream.yaml` with the `stream` profile and
`stream-tools` for producer and operator commands. Those results cover raw
batch output and stream replay on earlier source and their lab fixtures. The
four-node Cassandra trial covers replica placement and quorum behavior. The
managed startup, private bind, and lifecycle coverage is recorded separately
in the table above. [Durable batch validation](https://github.com/Yoruxyv/tachyron/pull/56)
and [stream validation](https://github.com/Yoruxyv/tachyron/pull/57).

## Hosts and filesystems

- The stock live runs used GitHub-hosted Ubuntu 24.04 x86-64, Docker Engine
  28.0.4 and Compose 2.38.2. The Linux batch and stream run checked private bind
  access by UID 10001 and denial for an unrelated UID. Persistent state used
  Docker-managed local volumes on the same engine.
- Windows with an NTFS checkout and Docker Desktop's Linux x86-64 engine
  29.6.2 with Compose 5.3.1 has local application and private-bind evidence for
  standalone, batch and stream, plus standalone recovery evidence. The local
  validation copies assigned explicit, temporary subnets because the engine
  could not allocate from its default
  pools. Those runs establish application integration with the adjusted network
  configuration. [Launcher validation](https://github.com/Yoruxyv/tachyron/pull/79)
  and [recovery validation](https://github.com/Yoruxyv/tachyron/pull/82).
- Stock Windows end-to-end startup and restore on an engine with available pools,
  other Desktop platforms, ARM64, alternate bind or volume filesystems, and user
  namespace configurations lack live acceptance in these runs. The documented
  distributed preview expects Linux x86-64. Physical LAN worker participation
  requires the [two-host check](remote-workers.md#validate-two-physical-hosts).

## Interrupted operations

The hosted standalone run observed SIGINT during resume, exit 130, a readable
ownership status, and successful explicit recovery. Deterministic startup and
restore tests cover incomplete ownership and refusal. A real interruption
during fresh Compose startup and a real interruption during standalone restore
after destination allocation still need live verification. An exited process
alone cannot establish clean application shutdown or backup consistency.

For a future live check, use disposable stock standalone projects on a local
engine with enough capacity. Wait for the pending receipt and the first owned
Docker resource before interrupting the foreground startup or restore process.
Keep the source and restore destination separate. Record the signal and exit
code, full resource identities before and after, receipt state, status and a
refused managed transition. Compare the source resources and archive digest
before attempting a clean retry in a fresh project. Clean up only resources
whose disposable ownership can be verified.

After an interruption, run [launcher status](deployment-launcher.md#inspect-stop-resume-and-restart)
using the original engine and selection. If the receipt is pending, preserve it
and the project's containers, networks and volumes. Managed transitions require a
completed receipt. For interrupted restore, preserve the source and the original
archive and digest. If an immediate retry is necessary, use a fresh verified
destination project after checking capacity. Review the partial project separately
with its owner. [Backup and restore guidance](deployment-launcher.md#back-up-and-restore-standalone-data).
