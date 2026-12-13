# Tachyron

Process a folder of PNG or JPEG images and find out how many CPU workers help on
your machine. Tachyron resizes images to grayscale PNGs, records per-image
outcomes, and lets you compare real runs from a local dashboard. Use the CLI for
batch processing or the loopback API for automation.

[Quickstart](#quickstart) · [Benchmark results](#cross-device-benchmark-results) · [More screenshots](#see-real-runs) · [API](docs/api.md) · [Contribute](#contribute)

![Tachyron Performance Overview with elapsed time, speedup, CPU utilization, and efficiency for a measured worker comparison](docs/images/performance-overview.png)

_Captured in the Docker deployment. The benchmark processed 64 JPEGs at
256 × 256 output with direct sequential execution and pools of 1, 2, and 4 workers.
Each configuration had one warm-up and five measured runs._

## Choose a mode

| Mode                  | Use it to                                                                                                |
| --------------------- | -------------------------------------------------------------------------------------------------------- |
| **Benchmark**         | Compare repeated runs on the same workload. The default matrix is 1/2/4/8, with custom counts available. |
| **Manual**            | Process one batch with a fixed worker count and inspect the receipt.                                     |
| **Adaptive**          | Measure bounded samples before choosing a worker count for one full run.                                 |
| **Reuse calibration** | Run again with a compatible measured worker count and transform, without recalibrating.                  |

## Cross-device benchmark results

Five Windows devices each benchmarked the same 96 images using direct sequential
execution and pools of 1, 2, 4, and 8 workers. For this workload, four workers
reduced mean batch time on every device compared with sequential execution.
Eight workers had the lowest observed mean on three devices and higher
sampled peak memory than four workers on all five. All 150 batches passed
decoded-output checks and recorded the same pixel digest.

**[Full report and device specs](docs/evidence/cross-device-benchmark/README.md)** ·
[Methodology](docs/evidence/cross-device-benchmark/README.md#1-experimental-method) ·
[Supporting data](docs/evidence/cross-device-benchmark/README.md#supporting-evidence)

![Sequential-relative speedup and images per second for direct sequential execution and 1, 2, 4, and 8 workers on five Windows devices](docs/evidence/cross-device-benchmark/figures/02-scaling-and-throughput.png)

## Quickstart

Install Git to clone the repository. The native paths use CPython 3.11–3.14 and
[uv 0.13.4](https://docs.astral.sh/uv/getting-started/installation/).
Windows and Linux are covered by CI. Use a local output filesystem that supports
hard links, such as NTFS or ext4. On Windows, a short checkout path helps if
Pillow reports a DLL path length error.

```sh
git clone https://github.com/Yoruxyv/tachyron.git
cd tachyron
```

### CLI users

From the checkout root, install the CLI into an isolated uv tool environment.
The CLI needs only the base Python package.

```sh
uv tool install ./apps/server
```

If your shell cannot find the commands, run `uv tool update-shell`, then open
a new terminal.

From any working directory with an `images/` folder containing PNG or JPEG
files, create a `results/` folder if needed and run:

```sh
tachyron-execute run ./images --output ./results/first-run --workers 1
tachyron-execute inspect ./results/first-run
```

Use a fresh output directory for every run. The local execution CLI accepts
up to 10,000 files, subject to resource limits. The installation also exposes
`tachyron-process` and `tachyron-benchmark`.

The tool install resolves compatible dependency versions from package metadata
without using the checkout’s lockfile. For pinned dependencies, use the
[locked benchmark commands](docs/benchmarking.md#cli-and-python-usage).
After checking out the revision you want, refresh your CLI from the checkout
root with `uv tool install --reinstall ./apps/server`.
[CLI options and receipts](docs/local-execution.md)

### Dashboard users

Choose a startup path before running any commands.

| Startup path                                                 | Use it for                                                                                                                                                                                                                                 | Launcher lifecycle and backup                                                                                                                         |
| ------------------------------------------------------------ | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------ | ----------------------------------------------------------------------------------------------------------------------------------------------------- |
| [Native standalone](#native-setup)                           | Local experiments with Python, uv, Node.js and npm.                                                                                                                                                                                        | Start and stop the local processes yourself.                                                                                                          |
| [Raw standalone Compose](#docker-compose)                    | The standalone dashboard on a local Linux Docker engine.                                                                                                                                                                                   | Use Compose lifecycle commands.                                                                                                                       |
| [Managed standalone](docs/deployment-launcher.md#standalone) | The same standalone dashboard with launcher-owned lifecycle.                                                                                                                                                                               | Ownership receipt, managed stop/resume/restart, and [standalone backup and restore](docs/deployment-launcher.md#back-up-and-restore-standalone-data). |
| Distributed batch                                            | A finite grayscale dataset on a Linux x86-64 engine with Cassandra and authenticated workers. [Managed setup](docs/deployment-launcher.md#batch-and-stream) · [Raw Compose](docs/distributed-batch.md#start-a-batch)                       | Managed startup records ownership for lifecycle commands.                                                                                             |
| Distributed stream                                           | Continuous grayscale ingress and replay on a Linux x86-64 engine with JetStream, Cassandra and authenticated workers. [Managed setup](docs/deployment-launcher.md#batch-and-stream) · [Raw Compose](docs/distributed-stream.md#deployment) | Managed startup records ownership for lifecycle commands.                                                                                             |

Only launcher-started projects with a completed ownership receipt support managed
lifecycle. The launcher backup and restore workflow is for managed standalone
data. [Ownership and lifecycle](docs/deployment-launcher.md#inspect-stop-resume-and-restart)

Compose users can run the read-only [preflight](docs/deployment-preflight.md)
for their exact startup selection. The launcher runs it before fresh startup.
Preflight reports observed prerequisites. A dashboard or `/health` response
confirms reachability and liveness. For distributed workloads, check
authenticated access, dependency availability and worker participation after
explicit workload admission. [Readiness checks](docs/deployment-preflight.md#readiness-after-startup)

For standalone, use a folder of PNG or JPEG images. If you need sample input,
[create the two-image example](docs/processing.md#reproducible-example) before
starting the API. After startup, finish or skip **Quick Start** and open
**Experiments → Import folder**. Review the included files, check the confirmation
box, and submit the import. Wait for **Dataset registered**.

Choose **Manual** to process the images once and check acknowledged outcomes in
the [Live Worker Monitor](docs/operational-telemetry.md#live-worker-monitor). To
check the **Benchmark** workflow, enable **Quick test** and set measured
repetitions to 1. After it completes, open **History**, select the saved run, and
choose **Compare this run**. If the benchmark reports insufficient capacity,
select fewer workers or free memory before retrying.
[Read the comparison](docs/dashboard.md#read-a-comparison)

#### Quick Launch

From the Tachyron checkout, run:

```sh
python -m scripts.compose_launch quick
```

Choose **Standalone**, **Distributed Batch**, or **Distributed Stream**.
Standalone uses Python, uv, Node.js and npm locally. Batch and Stream use a
supported local Docker engine and ask for the folder or image for that mode.
[Quick Launch and switching modes](docs/deployment-launcher.md#quick-launch)

#### Native setup

Install Node.js 24.18.0 or later in the 24.x series and npm 11 alongside Python
and uv. Use `npm.cmd` if PowerShell blocks the `npm` script.
From the repository root, start the API and leave it running.

```sh
uv run --locked --project apps/server --no-dev --extra api uvicorn tachyron.api:app --host 127.0.0.1 --port 8000
```

In a second terminal, also from the repository root:

```sh
npm --prefix apps/web ci
npm --prefix apps/web run dev
```

Open the dashboard at [http://127.0.0.1:5173](http://127.0.0.1:5173).
[Dataset setup](docs/dashboard.md#run-locally) · [Troubleshooting](docs/dashboard.md#troubleshooting)

#### Docker Compose

Use Docker Engine 28 or newer with the Compose plugin and Linux containers.
On Windows and macOS, start Docker Desktop with its Linux engine.
Stop the native Tachyron API before starting Compose because both use port 8000.

Follow the [raw Compose startup guide](docs/docker.md#start-and-use) to prepare
your shell, run preflight, then start the matching project.
Open the dashboard at [http://127.0.0.1:8000](http://127.0.0.1:8000).
Use the same project and interpolation settings when stopping the services.
[Stop and retain data](docs/docker.md#data-and-shutdown)

### Contribute

Use [CONTRIBUTING.md](CONTRIBUTING.md) to set up the development environment,
run tests, and submit pull requests. The [architecture map](docs/architecture.md)
traces runtime ownership and links to implementation guides. For issues, include
your platform, exact command, and a shareable workload or sanitized receipt.

## See real runs

<details>
<summary>Live Worker Monitor during a Manual run</summary>

![Live Worker Monitor showing acknowledged outcomes, two confirmed workers, and the retained-run controls during a Manual run](docs/images/live-worker-monitor.png)

Two workers processed 64 JPEGs. The recording shows worker observations and
acknowledged outcomes during the run. [Watch the recording](docs/images/worker-activity.gif).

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

## Experimental limits

- **Adaptive can cost more than a fixed run.** Include calibration in elapsed
  time. Inconclusive measurements can lead to a fallback. Reuse requires a
  measured selection, a matching workload and runtime, and sufficient current
  capacity. [Adaptive policy and reuse](docs/adaptive-execution.md)
- **Benchmarks are host-dependent.** Wall time includes pool startup, image I/O,
  and shutdown. CPU and memory are sampled, and storage and competing workloads
  affect results. [How to interpret results](docs/benchmarking.md)
- **Worker observations are bounded.** The monitor shows activity it received.
  If events are missing, use receipts for acknowledged outcomes.
  [Telemetry and recovery](docs/operational-telemetry.md)
- **Keep the API on loopback.** It trusts the local operator and has no account
  authentication. Native clients must send `X-Tachyron-Request: 1` on mutations
  and operational polling. [API request rules](docs/api.md)

## License

[MIT License](LICENSE)
