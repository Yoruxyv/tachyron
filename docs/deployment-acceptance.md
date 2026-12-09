# Compose deployment acceptance

Live evidence applies to the product revision, host environment, and exact
Compose selection recorded below. The
[preflight guide](deployment-preflight.md) lists the supported selections and
explains what rendering and read-only checks establish.

## Managed and standalone stock selections

The guide and fourth-node jobs used product revision
`bced7d456d454b6ff46f4fee2d4398fdcc0d531c`. The batch and stream guide jobs
exercised the launcher grant, refresh locking, manual operator entry, explicit
workload admission, digest-verified downloads, same-volume resume, and scoped
stop and cleanup. The fourth-node jobs verified private read-only mounts,
authenticated workload admission, committed outputs, and scoped cleanup.

| Exact stock Compose files                                                                       | Profiles and Cassandra nodes                 | Live evidence                                                                                                                                                                                                                                                                                                                                                                                        |
| ----------------------------------------------------------------------------------------------- | -------------------------------------------- | ---------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `compose.distributed.yaml` + `compose.observability.batch.yaml`                                 | `distributed`, three nodes                   | Both workers enrolled. The observed worker completed the two-image batch. Both committed outputs matched their original bytes after resume. [Batch guide job](https://github.com/Yoruxyv/tachyron/actions/runs/48247760789/job/148110367345) · [Evidence](https://github.com/Yoruxyv/tachyron/actions/runs/48247760789/artifacts/16258510819)                                                        |
| `compose.stream.yaml` + `compose.observability.stream.yaml`                                     | `stream`, three nodes                        | A staged replay produced a distinct broker sequence for the same logical event. Direct JetStream reads corroborated the paused audit. A second event remained pending and committed after resume. [Stream guide job](https://github.com/Yoruxyv/tachyron/actions/runs/48247760789/job/148110366887) · [Evidence](https://github.com/Yoruxyv/tachyron/actions/runs/48247760789/artifacts/16258715848) |
| `compose.distributed.yaml` + `compose.observability.batch.yaml`                                 | `distributed` + `storage-fourth`, four nodes | A direct ring check observed `db4` Up/Normal. Both batch tasks committed verified outputs. [Fourth-node job](https://github.com/Yoruxyv/tachyron/actions/runs/48250478409/job/148119324196) · [Evidence](https://github.com/Yoruxyv/tachyron/actions/runs/48250478409/artifacts/16258549813)                                                                                                         |
| `compose.distributed.yaml` + `compose.observability.batch.yaml` + `compose.topology.batch.yaml` | `distributed` + `storage-fourth`, four nodes | A direct ring check observed `db4` Up/Normal. Both batch tasks committed verified outputs, and the coordinator's topology mount was read-only. [Fourth-node topology job](https://github.com/Yoruxyv/tachyron/actions/runs/48250478409/job/148119323603) · [Evidence](https://github.com/Yoruxyv/tachyron/actions/runs/48250478409/artifacts/16259346424)                                            |

The stream guide documents indeterminate offers, capacity backpressure, and
same-sequence redelivery. Those cases have documentation or controlled-test
coverage. The hosted stream guide job exercised staged replay and a retained
pending event. It left the retained records in place through verification.

Earlier stock lifecycle jobs used product revision
`60be9afd067c9de4df3da001ffb28c4f0aa97103`. The topology-enabled batch and stream
lanes passed in their shared run. That run's standalone interruption probe was
inconclusive, and the separate standalone run observed it successfully. The
standalone backup and restore run used product revision
`4c8877ecf4791553ee6381505e13f4272077822c`.

| Exact stock Compose files                                                                       | Profiles and Cassandra nodes | Live evidence                                                                                                                                                                                                                                                                 |
| ----------------------------------------------------------------------------------------------- | ---------------------------- | ----------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `compose.yaml`                                                                                  | No profile                   | Fresh startup, status, stop, resume, restart, recovery after interrupted resume, and retained history and output parity. [Standalone lifecycle run](https://github.com/Yoruxyv/tachyron/actions/runs/47808143377)                                                             |
| `compose.yaml`                                                                                  | No profile                   | Managed stop, verified private backup, mutation refusals, fresh-project restore on the same engine, and retained catalog, history, receipts, and output parity after explicit resume. [Standalone recovery run](https://github.com/Yoruxyv/tachyron/actions/runs/47829451842) |
| `compose.distributed.yaml` + `compose.observability.batch.yaml` + `compose.topology.batch.yaml` | `distributed`, three nodes   | Authenticated workload admission, retained resources, stop/resume/restart, ledger recovery, and committed output parity. [Batch and stream lifecycle run](https://github.com/Yoruxyv/tachyron/actions/runs/47802243491)                                                       |
| `compose.stream.yaml` + `compose.observability.stream.yaml` + `compose.topology.stream.yaml`    | `stream`, three nodes        | Authenticated workload admission, retained resources, stop/resume/restart, broker and ledger reconciliation at the observed watermark, and committed output parity. [Batch and stream lifecycle run](https://github.com/Yoruxyv/tachyron/actions/runs/47802243491)            |

## Raw stock selections

The [raw batch](distributed-batch.md#start-a-batch) and
[raw stream](distributed-stream.md#deployment) entry points use their own
credentials and CLI controls on private Compose bridges. The hosted raw jobs
used product revision `bced7d456d454b6ff46f4fee2d4398fdcc0d531c`.

| Exact stock Compose files  | Profiles and Cassandra nodes                                                  | Live evidence                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                      |
| -------------------------- | ----------------------------------------------------------------------------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------ |
| `compose.distributed.yaml` | `distributed`, three nodes                                                    | Three nodes reached Up/Normal. Native mTLS protected worker admission. Both tasks succeeded, and the copied grayscale PNGs matched the committed ledger digests and expected pixels. [Three-node raw batch job](https://github.com/Yoruxyv/tachyron/actions/runs/48259638373/job/148149949464) · [Evidence](https://github.com/Yoruxyv/tachyron/actions/runs/48259638373/artifacts/16263161632)                                                                                                                    |
| `compose.distributed.yaml` | `distributed` + `storage-fourth`, four nodes                                  | The three-node ring reached Up/Normal before `db4` joined. All four nodes reached Up/Normal before workload admission, and both tasks committed verified outputs. [Fourth-node raw batch job](https://github.com/Yoruxyv/tachyron/actions/runs/48259638373/job/148149948918) · [Evidence](https://github.com/Yoruxyv/tachyron/actions/runs/48259638373/artifacts/16263022389)                                                                                                                                      |
| `compose.stream.yaml`      | `stream`, three nodes, plus `stream-tools` for producer and operator one-offs | CLI publish and staged replay produced two retained sequences for one terminal logical event. The paused operator inspection confirmed both dispositions, and the copied PNG matched the committed digest and expected pixels. The broker refused a wrong password and a producer request to an operator subject. [Raw stream job](https://github.com/Yoruxyv/tachyron/actions/runs/48261146762/job/148155076903) · [Evidence](https://github.com/Yoruxyv/tachyron/actions/runs/48261146762/artifacts/16262638921) |

The raw lanes verified private read-only mounts, internal bridges, no published
ports, worker mTLS identity enforcement, and scoped stop and cleanup. The stream
fixture submitted the first event before starting the stock workers so it could
check mTLS while the consumer's per-event task listener was active.

The [preflight matrix](https://github.com/Yoruxyv/tachyron/pull/78) also covers
the advertised flag combinations through rendering and read-only checks.
Topology requires observability. The fourth storage profile applies to batch
only. Topology without observability and a fourth storage node in stream
mode are outside the supported selection matrix.

## Hosts and filesystems

- The stock hosted runs used GitHub-hosted Ubuntu 24.04 x86-64, Docker Engine
  28.0.4, and Compose 2.38.2. The current managed and raw jobs used ext4
  workspaces and Docker-managed local volumes. The managed jobs verified bind
  access by UID 10001 and denied access to the operator token from an
  unrelated UID.
- The stock managed batch and stream jobs prechecked four and five
  simultaneous default bridge allocations, respectively. Standalone uses two
  bridges. The same-engine restore job prechecked four for the source and
  recovery projects together. The raw batch and stream lanes prechecked two
  and three default bridges, respectively.
- Windows with an NTFS checkout and Docker Desktop's Linux x86-64 engine
  29.6.2 with Compose 5.3.1 has local integration and private-bind evidence
  for standalone, batch, and stream, plus standalone recovery evidence. Those
  fixtures used temporary explicit subnets after default-pool allocation
  failed. [Launcher validation](https://github.com/Yoruxyv/tachyron/pull/79) ·
  [Recovery validation](https://github.com/Yoruxyv/tachyron/pull/82)
- Stock Windows Docker Desktop on NTFS and macOS Docker Desktop still require
  host qualification under [#108](https://github.com/Yoruxyv/tachyron/issues/108).
  ARM64, alternate bind or volume filesystems, and user-namespace setups also
  lack live acceptance here. The distributed preview expects Linux x86-64.
  Physical LAN worker participation requires the
  [two-host check](remote-workers.md#validate-two-physical-hosts).

## Interrupted operations

The hosted standalone lifecycle run observed SIGINT during resume, exit 130,
readable ownership status, and successful explicit recovery. The validation
for [#107](https://github.com/Yoruxyv/tachyron/issues/107#issuecomment-7541980602)
covered fresh managed standalone startup and standalone restore on Windows
Docker Desktop. Its tested launcher and backup scripts match
`fae138df684db0ac145dcd4a17fb99beabc45574`, merged in
`b3c13e3e0a306b0821968fa0469326f0b2b102c0`.

The disposable startup fixture held the dashboard before it started and
terminated the launcher after the backend was running. The restore fixture
terminated the launcher after a file in the destination volume matched the
corresponding archive entry. Pending receipts and partial resources remained
in both cases. The launcher refused resume while the abandoned lock remained.
After the stale fixture lock was cleared, it refused mutations against the
unverified receipts. The source
archive and source volume payload digests matched before and after restore,
and unrelated Docker inventory matched. Both fixtures used explicitly assigned
bridges because the shared engine had exhausted its default address pools.

These checks cover launcher process interruption. Host or storage interruption
and physical power-loss durability remain tracked in
[#122](https://github.com/Yoruxyv/tachyron/issues/122). Use
[launcher status and recovery guidance](deployment-launcher.md#inspect-interrupted-startup-or-restore)
to inspect a pending receipt and its resources. For an interrupted restore,
retain the original archive and its digest and verify them before retrying in a
fresh project.
