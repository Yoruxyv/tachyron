# Tachyron

Tachyron processes PNG and JPEG folders on one machine and helps you measure how
different process-pool sizes affect the same workload. Use the CLI for local
batches, the API to automate runs on registered datasets, or the dashboard
to launch work, watch observed worker activity, and compare saved measurements.
Tachyron is experimental and designed for a trusted local user.

## Choose a workflow

| Goal                                                       | Workflow                                                   | What it produces                                                                                                                                       |
| ---------------------------------------------------------- | ---------------------------------------------------------- | ------------------------------------------------------------------------------------------------------------------------------------------------------ |
| Convert a folder with straightforward per-image reporting  | `tachyron-process`                                         | Grayscale PNGs and a batch report. Runs sequentially by default.                                                                                       |
| Finish a local batch with a known worker count             | **Manual** in Experiments or `tachyron-execute run`        | One execution with per-image receipts. The local CLI accepts up to 10,000 files, subject to resource limits.                                           |
| Let the current workload inform worker choice              | **Adaptive** in Experiments or `tachyron-execute adaptive` | A bounded experimental calibration followed by one full run when feasible. Insufficient evidence leads to an explicit fallback. Calibration adds time. |
| Repeat a workload with a measured worker choice            | **Reuse calibration** or `tachyron-execute reuse`          | One execution at a compatible, previously measured worker count and transform. Fallback decisions are ineligible.                                      |
| Compare worker counts under the same measurement procedure | **Benchmark** in Experiments or `tachyron-benchmark run`   | Repeated measurements, sampled CPU and memory, and portable evidence. The default matrix is 1/2/4/8.                                                   |

## Install from source

Use Git, standard CPython 3.11–3.14, and
[uv 0.11.32](https://docs.astral.sh/uv/getting-started/installation/).
CI tests those Python versions on Linux and Windows. The dashboard also needs
Node.js 24 (at least 24.18.0) and npm 11. Use a local filesystem that supports
hard links, such as NTFS or ext4, for outputs.

```sh
git clone https://github.com/Yoruxyv/tachyron.git
cd tachyron
uv sync --locked --project apps/server --no-dev
uv run --locked --project apps/server --no-dev tachyron-execute --help
```

The CLI uses Pillow and psutil. The [two-image example](docs/processing.md#reproducible-example)
generates inputs locally and checks your first processing run.

## Start the dashboard

From the repository root, start the API and keep its terminal open:

```sh
uv run --locked --project apps/server --no-dev --extra api uvicorn tachyron.api:app --host 127.0.0.1 --port 8000
```

From the same directory in a second terminal:

```sh
npm --prefix apps/web ci
npm --prefix apps/web run dev
```

Open [Tachyron](http://127.0.0.1:5173), then go to **Experiments → Import folder**.
A fresh checkout starts with an empty catalog. Pick a folder containing only PNG
and JPEG images, confirm the selection, and wait for it to appear in the dataset
selector. Choose **Manual** with one worker for a first run, or try **Benchmark**
with **Tiny functional test** for a quick check of the default 1/2/4/8 matrix.
[Dashboard workflow and environment-based registration](docs/dashboard.md#run-locally)

Keep the API on loopback. It trusts the operator's OS account and has no
account authentication. Native API clients must send `X-Tachyron-Request: 1`
on mutations and operational polling. [API rules and examples](docs/api.md)

## Process a large local batch

The command below assumes `datasets/example` and the `results` parent already
exist. Choose a new output directory outside the input dataset. The
[generated processing example](docs/processing.md#reproducible-example) creates
a small input if you want to try the workflow first.

```powershell
uv run --locked --project apps/server --no-dev tachyron-execute run datasets/example --output results/example-fixed4 --workers 4 --telemetry
uv run --locked --project apps/server --no-dev tachyron-execute inspect results/example-fixed4
uv run --locked --project apps/server --no-dev tachyron-execute inspect-telemetry results/example-fixed4
```

The transform applies EXIF orientation, composites transparency onto white,
resizes with Lanczos, and writes grayscale PNG. Operations account for
succeeded, failed, unknown, and unstarted inputs. An interrupted output
folder may contain acknowledged successes and unconfirmed work. Inspect
the receipts before deciding whether to start a fresh execution.
[Limits, exit codes, and recovery](docs/local-execution.md)

The 10,000-file limit applies to the operator-local execution path. Browser
registration and benchmark admission have separate limits.
[Dataset import limits](docs/dataset-imports.md#limits-and-image-acceptance)

## Compare and monitor

Run a benchmark on a dataset and an existing output parent:

```powershell
uv run --locked --project apps/server --no-dev tachyron-benchmark run datasets/example --output results/benchmark
uv run --locked --project apps/server --no-dev tachyron-benchmark compare results/benchmark/runs.json --output results/recomputed
```

Benchmarks time complete pool batches, including startup, image I/O and
shutdown. The default schedule uses one warm-up and five measured repetitions
per worker count. Use `--tiny` for a labeled functional check. When testing
custom counts, include `1` to measure the pool baseline used for speedup and
efficiency. Measurements depend on your host, storage, workload, and competing activity.
[Benchmark methodology and export formats](docs/benchmarking.md)

In the dashboard, **View all worker results** opens the full table and
measurement provenance for a saved comparison. **Live Worker Monitor**
follows Manual, Adaptive, and Reuse operations. It shows confirmed worker
observations and acknowledged outcomes. The event window is bounded, and missing
observations leave worker activity unknown. Use receipts to inspect outcomes.
[Dashboard workflows](docs/dashboard.md) · [Telemetry API and interpretation](docs/operational-telemetry.md)

## Troubleshoot

- **Tools or paths:** Check `uv --version`, `node --version`, and `npm --version`
  from the repository root. In PowerShell, use `npm.cmd` if script execution blocks
  `npm`. On Windows, use a short local checkout path if Pillow reports a DLL
  filename or extension that is too long.
- **API offline or port in use:** Check that the loopback server is running.
  `GET /health` and **API Tests → Check connection** check liveness. Resolve
  the port conflict before starting another instance. [Startup and recovery](docs/dashboard.md#troubleshooting)
- **Submission rejected:** Check the registered dataset, output limits, requested
  worker counts and whether another workload owns the coordinator or host lock.
  [API errors](docs/api.md#http-contract)
- **Adaptive fallback, slower work, or unavailable reuse:** Compare total time,
  including calibration, against a fixed run. Reuse requires a completed measured
  selection for the same workload and compatible runtime. If Adaptive falls back,
  run Manual or collect a measured selection on a representative dataset. If Reuse
  reports insufficient capacity, free resources or try Manual with fewer workers.
  [Adaptive policy and reuse requirements](docs/adaptive-execution.md#reuse-a-measured-selection)
- **Cancelled or failed run:** Allow dispatched work to settle, then read
  the receipt. [Outcome categories](docs/local-execution.md#outcomes-and-interruption)

## License

Tachyron is distributed under the [MIT License](LICENSE).

## Contribute

Use the [contributor quality guide](docs/quality.md) for the pinned tools,
local checks and browser tests. Start contributions on a focused feature, fix,
or docs branch. The pull request template asks for exact verification commands
and sanitized evidence. For a bug report, include
your platform, a reproducible workload description or safe fixture, the exact
command, and sanitized results. For performance changes, include the benchmark
context and raw evidence so reviewers can check the comparison.
