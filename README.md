# Tachyron

Tachyron is an open-source experimental workbench for learning sequential,
parallel, and distributed computing through reproducible image-processing
workloads. Start with a folder of PNG or JPEG images, process the same inputs
with different worker configurations, and inspect the outputs and evidence
behind the results.

Students can follow a workload from input to result. Educators can use the
same experiment to discuss process overhead, scaling, and failure recovery.
Developers and technical reviewers can inspect the receipts, measurement
protocols, and deployment boundaries.

[Quickstart](#quickstart) · [Standalone workflows](#standalone-workflows) · [Distributed workloads](#distributed-workloads) · [Benchmark results](#cross-device-benchmark-results) · [Academic context and project status](#academic-context-and-project-status)

![Tachyron Performance Overview with elapsed time, speedup, CPU utilization, and efficiency for a measured worker comparison](docs/images/performance-overview.png)

_Captured in the standalone Docker deployment. The benchmark processed 64
JPEGs at 256 × 256 output with direct sequential execution and pools of 1,
2, and 4 workers. Each configuration had one warm-up and five measured runs._

## Quickstart

Install Git and check out the source. Run the startup commands from the
repository root. Keep loopback port 8000 free. The native dashboard uses
port 5173 by default.

```sh
git clone https://github.com/Yoruxyv/tachyron.git
cd tachyron
```

### Dashboard users

| Startup path                        | Requirements                                                                                                                               | Dashboard            |
| ----------------------------------- | ------------------------------------------------------------------------------------------------------------------------------------------ | -------------------- |
| Native standalone                   | CPython 3.11–3.14, uv 0.13.4, Node.js 24.18.0 or later in the 24.x series, and npm 11                                                      | Port 5173 by default |
| Standalone Compose                  | CPython 3.11 or newer for launcher or preflight commands, plus a local Docker Engine 28+ in Linux mode with the Compose v2 or newer plugin | Port 8000            |
| Managed Distributed Batch or Stream | CPython 3.11 or newer, uv 0.13.4, and a local Linux x86-64 Docker engine with the same Docker and Compose minimums                         | Port 8000            |

Use the checkout's exact [uv version](https://github.com/astral-sh/uv/releases/tag/0.13.4).
On Windows, use `npm.cmd` if PowerShell blocks the npm script. On Linux,
distributed preparation needs `setfacl` when the host user differs from container
UID 10001. For Docker Desktop, select the Linux engine and check the platform
coverage below.

#### Quick Launch

Run this in an interactive terminal.

```sh
python -m scripts.compose_launch quick
```

- **Standalone (native)** installs locked API and frontend dependencies, selects
  the first available dashboard port from 5173, 4174, and 4173, starts both
  processes, and opens the browser after readiness checks. Press Ctrl+C in the
  launch terminal to stop both processes.
- **Distributed Batch** prompts for a dataset folder. **Distributed Stream**
  prompts for one approved image. Each creates a fresh managed Compose project
  and a private configuration directory under your home directory, then opens
  the authenticated dashboard. Keep the printed project name and directory.
  Admit the workload explicitly in the dashboard.

To switch modes, stop the native processes or use the managed launcher's
`stop` with the original deployment selection before running Quick Launch
again. Each deployment keeps its own data.
[Quick Launch and switching modes](docs/deployment-launcher.md#quick-launch)

#### Native setup

Start the API in one terminal and leave it running.

```sh
uv run --locked --project apps/server --no-dev --extra api uvicorn tachyron.api:app --host 127.0.0.1 --port 8000
```

In a second terminal at the checkout root, install and start the frontend.

```sh
npm --prefix apps/web ci
npm --prefix apps/web run dev
```

Open [http://127.0.0.1:5173](http://127.0.0.1:5173).
[Dataset setup and native troubleshooting](docs/dashboard.md#run-locally)

#### Docker Compose

For a launcher-owned standalone deployment, run:

```sh
python -m scripts.compose_launch start
```

For direct control with standalone Compose, follow the
[preflight environment setup](docs/deployment-preflight.md#match-the-startup-command-to-the-preflight).
With no checkout `.env` or conflicting Compose settings, run the preflight,
review its output, then start the project it checked.

```sh
python -m scripts.compose_preflight
docker compose --project-directory . -p tachyron -f compose.yaml up --build --detach --wait
```

Open [http://127.0.0.1:8000](http://127.0.0.1:8000). Match the project and
interpolation settings when stopping or resuming it.
[Direct Compose setup and shutdown](docs/docker.md#start-and-use) ·
[Managed lifecycle](docs/deployment-launcher.md#inspect-stop-resume-and-restart)

#### Managed distributed startup without Quick Launch

Use a fresh project name and a new configuration directory under an
owner-controlled parent outside the checkout. Supply an existing PNG/JPEG
folder for Batch or one PNG/JPEG up to 1 MiB for Stream. This PowerShell
example selects Batch. For Stream, set `$mode` to `'stream'`, choose a fresh
project and configuration directory, and set `$datasetInput` to the image path.

```powershell
$mode = 'batch'
$project = 'batch-first'
$private = 'C:/private/tachyron/batch-first'
$datasetInput = 'C:/data/images'
$selection = @('--mode', $mode, '--project', $project, '--config-dir', $private)

uv run --locked --project apps/server --extra dev python -m scripts.compose_launch prepare @selection --input $datasetInput
uv run --locked --project apps/server --extra dev python -m scripts.compose_launch start @selection
uv run --locked --project apps/server --extra dev python -m scripts.compose_launch open-dashboard @selection
```

Startup runs preflight. The Batch and Stream first-run guides include POSIX
shell commands, explicit preflight, and result verification.
[Batch](docs/distributed-batch.md#first-run-with-the-deployment-launcher) ·
[Stream](docs/distributed-stream.md#first-run-with-the-deployment-launcher)

### CLI users

Install the base Python package into an isolated uv tool environment from
the checkout root. If the shell cannot find the installed commands, run
`uv tool update-shell` and open a new terminal.

```sh
uv tool install ./apps/server
```

From a directory with PNG or JPEG files in `images/`, use an existing
`results/` parent and a fresh output directory for each run. Use a local
filesystem with hard links, such as NTFS or ext4.

```sh
tachyron-execute run ./images --output ./results/first-run --workers 1
tachyron-execute inspect ./results/first-run
```

The install also exposes `tachyron-process` for direct sequential or pool
execution and `tachyron-benchmark` for repeated comparisons and exports. In
`tachyron-process`, omitting `--workers` uses the calling process. Explicitly
requesting one worker creates a pool. The tool installation resolves
compatible dependencies from package metadata. Use the checkout lockfile
for pinned benchmark reruns. After switching revisions, refresh the installed
CLI with `uv tool install --reinstall ./apps/server` from the checkout root.
[CLI and receipts](docs/local-execution.md) · [Locked benchmark commands](docs/benchmarking.md#cli-and-python-usage)

## Standalone workflows

Start with the [two-image example](docs/processing.md#reproducible-example) or
your own folder. Finish or skip **Quick Start**, then open **Experiments →
Import folder**. Review the included files, confirm the import, and wait for
**Dataset registered**. The operator can also register server-side datasets.
[Troubleshoot imports](docs/dataset-imports.md) · [Configure API datasets](docs/api.md#configure-and-run)

| Workflow              | When to use it                                                                                                                                                                                                                                                                |
| --------------------- | ----------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| **Manual**            | Process the dataset once with a fixed pool of 1, 2, 4, or 8 workers. Start here to check outputs and inspect acknowledged outcomes in **Live Worker Monitor**.                                                                                                                |
| **Benchmark**         | Compare warm-up and measured batches on the same workload. The default pool matrix is 1/2/4/8. Choose a preset or custom counts, and enable **Compare with sequential execution** for a direct baseline and decoded-output parity. Open a saved comparison from **History**.  |
| **Adaptive**          | Profile bounded samples, measure candidate worker counts, then run the full grayscale workload once. Inconclusive evidence can lead to a one-worker fallback if capacity permits. **Calibrate full workload** is a separate option for recurring datasets of up to 40 images. |
| **Reuse calibration** | Apply a compatible measured selection's worker count and transform to another run. Reuse checks the workload, runtime, and available capacity. A fallback is ineligible.                                                                                                      |

Manual and Benchmark offer Resize + Grayscale, Resize + RGB, Resize +
Gaussian Blur, and Resize + Edge Detection. Outputs are PNGs. Adaptive and
Reuse use grayscale. **Quick test** with one measured repetition and a small
worker selection checks the Benchmark workflow. Use a regular benchmark to
study performance and include calibration time when assessing Adaptive.

The dashboard provides live worker observations, retained operational runs,
benchmark history, comparison charts, exports, and API diagnostics.
Operational receipts record acknowledged outcomes and can be inspected after
live snapshots expire. Cancellation is cooperative and dispatched work can
still finish.
[Dashboard guide](docs/dashboard.md) · [Image contract](docs/processing.md#image-contract) ·
[Adaptive and Reuse](docs/adaptive-execution.md) · [Inspect persisted receipts](docs/operational-telemetry.md#inspect-persisted-receipts)

## Distributed workloads

The stock Batch and Stream deployments each use two authenticated worker
agents and three Cassandra nodes. Both managed modes produce 256 × 256
grayscale PNGs. The distributed workspace shows workload outcomes, active
worker sessions, committed participation, verified downloads, and evidence
exports. Its diagnostic views cover observed topology, RPC, storage, broker
activity in Stream, task recovery, and performance.

Stock Distributed Batch accepts up to 1,000 images and 512 MiB of combined
compressed input. Network communication and task coordination add overhead,
so a distributed run can take longer than a standalone run on the same workload.

| Mode                   | Admit and verify a workload                                                                                                                                                                                                                                                                                                                                                              |
| ---------------------- | ---------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| **Distributed Batch**  | At preparation, choose a finite PNG/JPEG folder. Batch uses the folder in place, so keep it readable by container UID 10001 and unchanged for recovery. Use **Start or resume batch**, then inspect committed task outcomes and select **Verify and download**.                                                                                                                          |
| **Distributed Stream** | Preparation stages one approved PNG/JPEG of up to 1 MiB. Select **Offer event** and explicitly **Start consumer**. Watch delivery and task outcome evidence, then verify the committed download. The workspace supports consumer pause, staged replay, and a paused backlog audit. A broker sequence confirms an offer. A committed task and its verified download establish processing. |

Read dataset paths, broker records, and results in the deployment that owns
them. A standalone browser import does not supply a Batch folder or Stream
input. Batch input and private configuration directories must be separate
and neither may contain the other. The stock Stream consumer handles one
event at a time. Repeated deliveries and separate replay records can refer
to the same logical event.
[Batch guide](docs/distributed-batch.md) · [Stream guide](docs/distributed-stream.md) ·
[Distributed observability](docs/distributed-observability.md)

### Automatic authentication and recovery

Quick Launch and `open-dashboard` use a short-lived, single-use browser grant
for managed Batch and Stream. The operator token stays server-side during
managed access. A refresh in the same tab can restore the session by proving
possession of its browser key. Sessions expire after 30 minutes or five
minutes without authenticated requests. API restart, token replacement, or
opening a new managed session can invalidate existing access.

If the dashboard locks and recovery fails, run Quick Launch and choose
**Reopen a managed dashboard** with the original private configuration folder,
or rerun `open-dashboard` using the original mode, project and private
directory. For older images or manual recovery, open **Distributed** at the
loopback dashboard, expand **Advanced: enter an operator token**, and enter the
contents of the private `operator.token` file. Keep credentials out of logs and reports.
[Managed dashboard access](docs/deployment-launcher.md#open-the-managed-dashboard)

If startup is interrupted, preserve the private directory, ownership receipt
and volumes. Run `status` using the original selection before retrying. Managed
`stop`, `resume`, and `restart` operate on owned resources. Check authenticated
access and Cassandra, Workers, and, for Stream, JetStream before admitting
work. Dashboard health confirms reachability. Use task rows and verified
outputs to confirm actual worker participation and results.
[Interrupted startup and restore](docs/deployment-launcher.md#inspect-interrupted-startup-or-restore) ·
[Readiness checks](docs/deployment-preflight.md#readiness-after-startup)

Managed Batch and Stream also document operator-led
[certificate renewal](docs/deployment-launcher.md#renew-managed-batch-and-stream-tls)
and [operator and broker secret rotation](docs/deployment-launcher.md#rotate-managed-operator-and-broker-secrets).

### Optional distributed previews

These capabilities have specific deployment and evidence boundaries. Follow the
guide for each selection.

- Separate [remote worker transport](docs/remote-workers.md) for one mTLS gRPC
  batch, with a documented two-physical-host validation procedure.
- Direct Compose [Batch](docs/distributed-batch.md#start-a-batch) and
  [Stream](docs/distributed-stream.md#deployment) for explicit operator and
  credential setup, plus a Batch-only fourth Cassandra node and optional
  [observed topology](docs/distributed-topology.md).
- Raw Batch and Stream [RGB processing](docs/distributed-rgb.md) at 256 × 256.
  Raw Batch also has [worker capacity advisories](docs/distributed-worker-calibration.md),
  an opt-in [second result store](docs/distributed-batch.md#opt-in-to-a-second-result-store),
  and [operator-controlled fenced coordinator replacement](docs/distributed-coordinator-failover.md).
- Raw Stream has separate opt-in [two-slot processing](docs/distributed-stream-two-slots.md)
  and [clustered JetStream](docs/distributed-stream.md#opt-in-clustered-jetstream-preview)
  selections. [JetStream diagnostics](docs/jetstream-diagnostics.md) distinguish
  broker records from logical outcomes.
- Optional [telemetry retention](docs/distributed-telemetry-retention.md),
  [Cassandra diagnostics](docs/cassandra-diagnostics.md), and
  [matched historical performance evidence](docs/matched-performance.md).
  [Coordinated offline recovery](docs/distributed-backup-recovery.md) covers
  specific launcher-owned raw selections on the same engine and revision.

## Architecture

| Layer                | Stack and responsibility                                                                                                                                                                                                                                                   |
| -------------------- | -------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| Processing           | CPython and Pillow validate frozen inputs and perform versioned transforms. Direct execution uses the controller process. Local multiprocessing uses spawned Python workers. psutil samples process-tree resource use.                                                     |
| Standalone services  | FastAPI and Uvicorn serve the loopback API. SQLite stores the dataset catalog and benchmark history. Outputs and operational receipts live on disk.                                                                                                                        |
| Dashboard            | React, TypeScript, Vite, Tailwind CSS, and Chart.js. Vite proxies the API for native use. Nginx serves the built dashboard and proxies the API in Compose.                                                                                                                 |
| Distributed services | A coordinator leases tasks to mTLS gRPC workers. Cassandra stores task ownership and terminal outcomes. Stream adds NATS JetStream for retained ingress and replay. The coordinator publishes result files and the operator API verifies committed bytes when downloading. |
| Deployment           | Docker Compose selects the mode and optional overlays. The launcher manages private configuration, lifecycle receipts, and managed browser entry. Standalone backup and restore has its own contract.                                                                      |

[Architecture and code ownership](docs/architecture.md) · [API](docs/api.md) ·
[Evidence identity](docs/distributed-evidence.md) ·
[Standalone backup and restore](docs/deployment-launcher.md#back-up-and-restore-standalone-data)

## Cross-device benchmark results

Five Windows 11 x86-64 devices each ran the same 96-image workload with
128 × 128 grayscale outputs. The study used direct sequential execution
and pools of 1, 2, 4, and 8 workers, with one warm-up and five measured
repetitions per configuration on each device.

Four workers improved mean batch time on every device, with speedups of
**1.61× to 3.33×** relative to each device's sequential baseline. Eight workers
had the lowest observed mean on three devices and higher sampled peak memory
than four workers on all five. All 150 batches reported complete decoded-output
parity and the same ordered pixel digest. The source PNG outputs were unavailable
for independent re-decoding during consolidation.

These results describe one workload and one session per device. Pool startup
and shutdown count toward elapsed time. CPU and memory are sampled, and
uncontrolled conditions can affect timing. The study measured fixed worker
counts. Adaptive selection and distributed scaling require separate evidence.

[Full report and device specs](docs/evidence/cross-device-benchmark/README.md) ·
[Methodology](docs/evidence/cross-device-benchmark/README.md#1-experimental-method) ·
[Supporting data](docs/evidence/cross-device-benchmark/README.md#supporting-evidence)

![Sequential-relative speedup and images per second for direct sequential execution and 1, 2, 4, and 8 workers on five Windows devices](docs/evidence/cross-device-benchmark/figures/02-scaling-and-throughput.png)

## See real runs

<details>
<summary>Live Worker Monitor during a Manual run</summary>

![Live Worker Monitor showing acknowledged outcomes, two confirmed workers, and the retained-run controls during a Manual run](docs/images/live-worker-monitor.png)

Two workers processed 64 JPEGs. The recording shows observed worker activity
and acknowledged outcomes. [Watch the recording](docs/images/worker-activity.gif).

</details>

<details>
<summary>Adaptive calibration and its recorded decision</summary>

![Adaptive calibration showing 12 completed trials, a one-worker fallback, and final-processing outcomes](docs/images/adaptive-selection.png)

After 12 calibration trials, the run used a one-worker fallback and processed
all 600 images.

</details>

<details>
<summary>All Worker Results from the saved benchmark</summary>

![All Worker Results comparing direct sequential execution with 1, 2, and 4 process workers and showing decoded-output parity](docs/images/all-worker-results.png)

</details>

The [standalone onboarding audit](docs/evidence/standalone-onboarding.md) records
an automated walkthrough on a real Windows installation. A first-time
participant session remains outstanding. [Compose deployment acceptance](docs/deployment-acceptance.md)
records the exact revisions, environments, startup selections, and outcomes
for live standalone, Batch, and Stream checks, including verified results,
retained-state recovery, and the cases exercised for replay.

## Platforms, security, and limitations

- **Platforms.** Native standalone CI covers Windows and Ubuntu with CPython
  3.11–3.14. Use a local hard-link-capable output filesystem and keep Compose
  state on Docker-managed local volumes. The distributed preview targets Linux
  x86-64, with Python 3.13 in the supplied images. Published Compose evidence
  covers stock Ubuntu x86-64 and specific Windows Docker Desktop fixtures.
  Stock Windows and macOS Docker Desktop, ARM64, and physical two-host worker
  participation have outstanding qualification.
  [Host and filesystem evidence](docs/deployment-acceptance.md#hosts-and-filesystems)
- **Security.** Standalone trusts the local operator, has no account login, and
  must stay on loopback. Native API clients must include
  `X-Tachyron-Request: 1` for mutations and operational polling. The managed
  distributed gateway is also loopback-only. Operator authentication, worker
  mTLS and broker permissions protect different interfaces. Keep private
  configuration and credentials local. The host administrator, Docker daemon
  and dashboard origin are trusted. Raw Compose uses private networks with no
  published ports in the stock selections.
  [API request rules](docs/api.md) · [Credential boundaries](docs/deployment-launcher.md#credentials-and-permissions)
- **Measurement and failure.** Resource admission can refuse a workload.
  Calibration adds work and can fall back. Worker and task observations can
  be incomplete. Use retained receipts for acknowledged outcomes and verified
  downloads for committed results. Recovery evidence applies to the exact
  profiles and failures exercised.
  [Benchmark methodology](docs/benchmarking.md) · [Recovery evidence](docs/distributed-recovery.md)
- **Validation scope.** Repository and deployment evidence applies to the
  recorded revisions and configurations. Broader interruption, platform,
  accessibility and release qualification coverage remains incomplete.
  [Deployment acceptance](docs/deployment-acceptance.md) · [Release qualification record](docs/release-qualification.md)

## Academic context and project status

Tachyron was developed for an undergraduate Distributed Systems course at
Universitas Mikroskil, Indonesia. The image workload gives the project a
repeatable way to examine process isolation, scaling, task ownership, replay,
and recovery while checking that executions produce the expected outputs.

Active development is concluding with the completion of the course assignment.
The repository remains available as an open-source learning and reference
project. Production readiness is not claimed, and ongoing maintenance is not
guaranteed.

## Contribute

Constructive feedback, reproducible bug reports, and corrections of technical
inaccuracies are welcome. Include the revision, platform, exact steps, and
expected and observed behavior. Where possible, attach a shareable sample
workload or sanitized receipt.
[Contributing guide](CONTRIBUTING.md) · [Issue tracker](https://github.com/Yoruxyv/tachyron/issues)

Repository contributors include Hans Valerie, Justin Wisely, Jensen, and
Wellson. Thanks to the participants who contributed benchmark runs. Their
devices are anonymized in the [cross-device report](docs/evidence/cross-device-benchmark/README.md#2-device-specifications).
[Repository contribution history](https://github.com/Yoruxyv/tachyron/graphs/contributors)

## License

Tachyron is available under the [MIT License](LICENSE), copyright 2026
Hans Valerie. See the [third-party notices](apps/server/THIRD-PARTY-NOTICES.md) for
bundled components.
