# Tachyron dashboard

Use the dashboard to register local datasets, run image-processing jobs, observe
worker activity, and compare saved benchmarks. The backend owns job status,
receipts and measurements.

## Run locally

For a containerized deployment, see the [Docker Compose guide](docker.md).

Follow the [dashboard setup and prerequisites](../README.md#dashboard-users).
Run the following commands from the repository root in two terminals.

The dataset catalog starts empty. You can import a folder in Experiments or
optionally register existing folders before API startup. For example, after
[creating the two-image dataset](processing.md#reproducible-example), set this in
the API terminal:

```powershell
$env:TACHYRON_DATASETS = '{"example":"datasets/example"}'
```

In a POSIX shell, use `export TACHYRON_DATASETS='{"example":"datasets/example"}'`.
Relative paths are resolved from the API's working directory. Then start the API:

```sh
uv run --locked --project apps/server --no-dev --extra api uvicorn tachyron.api:app --host 127.0.0.1 --port 8000
```

In a second terminal, install the locked frontend dependencies and start Vite:

```powershell
npm --prefix apps/web ci
npm --prefix apps/web run dev
```

Open [the dashboard](http://127.0.0.1:5173). Vite proxies `/api` and `/health`
to the API. Set `TACHYRON_API_URL` in the Vite process only when using another
local API target. Serve those routes on the same origin when serving the built
frontend. The app assumes a trusted local operator. [API request boundary](api.md#local-request-boundary)

## Navigate the workspace

**Local lab** contains Overview, Experiments, Compare and History. Use
**Distributed** for cluster workloads and **Support** for API Diagnostics.
On desktop the sidebar and workspace scroll independently. On a narrow
screen, open **Navigation** to choose a section or replay **Quick Start**.
Escape or **Close** returns focus to the menu button. Use **Skip to
content** to bypass navigation and Ctrl+K or Cmd+K to search History.

**Quick Start** follows the configured deployment. Standalone introduces local
experiments and results. The distributed tours cover operator access, the configured
batch dataset or approved stream input, and the first verified download. The tour
keeps the current route and can be dismissed or replayed at any time.

Existing links such as `#experiments`, `#distributed` and saved comparison
links retain their meaning. Grouped links such as `#local/experiments`,
`#cluster/overview` and `#support/api` also open their corresponding views.
The app remembers each screen's scroll position while the dashboard stays open.

The distributed workspace has direct links for [Infrastructure](#distributed-diagnostics), Workers & RPC, Cassandra, Stream, Recovery and Performance. The existing `#distributed` link opens the overview.

### Distributed diagnostics

From the dashboard, open `#cluster/infrastructure`, `#cluster/workers`,
`#cluster/storage`, `#cluster/stream`, `#cluster/recovery` or
`#cluster/performance`. Narrow screens use the **Diagnostic view** control.
The Stream destination is available when the stream profile is enabled.
The overview contains the scoped workload outcomes, verified downloads and
evidence export. Diagnostic navigation shares the current operator session.

Use Infrastructure for observed Docker membership, Workers & RPC for
authenticated sessions and committed task participation, and Cassandra for
intended replicas and separately labeled historical trials. Stream keeps broker
delivery and logical processing distinct. Recovery shows recorded offsets within
one observer clock. Performance compares retained measurements with matching
timing boundaries and breaks live rate series at unsupported gaps.
[Distributed evidence contract](distributed-evidence.md)

## Run a workload

The optional **Distributed** workspace uses a separately configured local
operator API for durable grayscale batches and continuous streams. Its worker
and delivery observations have distinct sources from saved benchmarks.
[Distributed setup and measurement contract](distributed-observability.md)

1. Open **Experiments**. Choose a registered dataset or select **Import folder**.
   The import review lists selected paths and allows explicit exclusions of valid
   files. Remove unsupported entries from the folder before starting an upload.
   Wait for server validation and registration to finish. After a browser reload,
   verify the dataset picker before starting another workload. Registered imports
   remain available even if the picker shows a different dataset.
   [Folder import limits and recovery](dataset-imports.md)
2. Choose an execution mode and set output dimensions when the mode offers them.
   Benchmark and Manual offer **Resize + Grayscale** (the default), **Resize + RGB**,
   **Resize + Gaussian Blur**, and **Resize + Edge Detection**. Gaussian Blur softens
   resized RGB using a fixed 2 px radius and needs extra worker memory. Edge
   Detection highlights local contrast in resized grayscale and keeps its outer
   border. Both calibration modes use Grayscale. Reuse takes its grayscale transform from the
   saved calibration. [Processing operation contract](processing.md#operation-identity)
   - **Benchmark** repeats the same dataset and transform across 1, 2, 4 and 8
     workers by default. Choose the **1 / 2** preset or **Custom** for up to ten
     distinct counts from 1 through 16, subject to server admission. The **Run
     plan** shows planned measured and warm-up batches.
     Enable **Compare with sequential execution** to make
     direct execution the speedup baseline and show decoded-output coverage in
     Compare and All Worker Results. Sequential runs in the controller. A
     one-worker pool starts a separate process. **Quick test** allows fewer
     measured repetitions to check functionality. Its timings are unsuitable for
     performance comparisons. [Benchmark policy](benchmarking.md)
   - **Manual** processes the registered dataset once with 1, 2, 4 or 8 workers.
     If the server reports a resource limit, reduce dimensions or workers and
     check available memory and disk space.
   - **Adaptive** profiles and evaluates bounded samples before processing the full
     dataset once. It can abstain and fall back to one worker. Compare total time,
     including calibration, against a fixed run. [Adaptive policy](adaptive-execution.md)
     [Why Adaptive can fall back when a sample misses part of the dataset](adaptive-execution.md#when-adaptive-cannot-cover-the-dataset)
   - **Calibrate full workload** compares one and four workers on every image
     in a recurring dataset of up to 40 images. It can run up to 12 measured
     executions before producing final outputs. The live monitor shows how
     many trials finished and how long calibration took.
     [Full-workload method](adaptive-execution.md#calibrate-a-recurring-full-workload)
   - **Reuse calibration** uses the worker count and dimensions from a compatible
     measured decision. After a calibration completes with **Selected**, choose
     **Reuse this selection** in the live monitor, then **Start with reused
     calibration**. A **Fallback** result is ineligible. Two-image and other tiny
     test datasets can verify the workflow through fallback without yielding a
     reusable decision. [Reuse requirements](adaptive-execution.md#reuse-a-measured-selection)
3. Start explicitly. An accepted job can still be queued. Operational
   runs attach automatically to **Live Worker Monitor** below the configuration.
   The monitor shows acknowledged progress and confirmed worker observations.
   Benchmark progress counts warm-up and repeated batches. Open **Operational
   runs** from Benchmark mode to return to live or retained snapshots.
   The job and monitor label the admitted operation from the server response.
   [Operational telemetry](operational-telemetry.md#live-worker-monitor)
4. To stop, request cancellation from the corresponding job card or monitor.
   Dispatched work may still finish. Inspect the final outcome and counts before
   deciding whether to retry.

## Read a comparison

**Overview** identifies the saved run behind its KPIs and charts. Use
**Inspect comparison** to open that exact run.
**Compare** shows six metric charts followed by the measured table and, when
available, output verification for one saved benchmark. Choose a different saved
comparison at any time, including after following a link to a particular run.
Expand **Recorded environment and evidence IDs** to inspect provenance.
**History** shows terminal benchmarks, paginated at 20 per page. Search and status
filters apply to the current page. Search by dataset name or by short or full
run ID. Saved runs use the registered display name when available, or a label
derived from the saved identifier. Use **Compare this run** for a shareable
comparison and expand **Full run identity** for the complete ID. The raw evidence
link opens the authoritative run record.

**View all worker results** opens a saved comparison at
`#compare/workers?experiment=<saved-job-id>`. The page shows all configurations
with measured rounds, one selectable chart, and a measured table. Expand
**Saved run identity and environment** for the underlying identifiers and host
details. The elapsed-time summary chart pins the measured baseline and the selected
count, then fills up to four slots by unrounded elapsed mean. Equal
means are disclosed. The inspection selector changes the displayed evidence.
It leaves the execution schedule intact.

| Metric                 | How to read it                                                                                       |
| ---------------------- | ---------------------------------------------------------------------------------------------------- |
| Elapsed time           | Mean measured batch wall time in seconds, including pool startup and shutdown.                       |
| Throughput             | Mean of per-run completed images per second.                                                         |
| CPU                    | Observed process-tree percentage of one logical core. Values can exceed 100%.                        |
| RSS                    | Sampled process-tree resident memory. It can miss short peaks and count shared pages more than once. |
| Speedup and efficiency | Ratios use the version's measured baseline. Missing baseline evidence leaves the ratios unavailable. |

V1 and v2 use the one-worker process pool as the baseline. V3 uses direct
sequential execution and leaves efficiency unavailable for the sequential row.
Compare and All Worker Results identify the baseline for the saved result.

Warm-ups are excluded from benchmark statistics. Use repetition count, sample
standard deviation, range and resource coverage to interpret variability.
An ideal line is theoretical. Separate saved comparisons retain separate contexts.
[Measurement and export details](benchmarking.md#statistics-and-provenance)

## Troubleshooting

- **API offline:** Confirm the API terminal reached startup and
  [the health endpoint](http://127.0.0.1:8000/health) responds. The sidebar's
  **Troubleshoot** action provides the local startup command and a connection
  retry. Liveness alone leaves dataset and job availability unverified.
- **Endpoint failure:** **API Diagnostics** checks liveness, the dataset
  registry and operational snapshots when you open it. **Refresh diagnostics**
  repeats the checks. Each check reports its HTTP status and browser-observed
  time to headers. Image-processing time and throughput are measured in **Compare**.
- **Port conflict:** A listener already owns the port. Use the running intended
  service or stop the instance you own before restarting. If using another local
  API port, set `TACHYRON_API_URL` before starting Vite. Keep the dashboard on
  port 5173 for the default allowed browser origin.
- **Dataset list is empty:** Import a folder in Experiments, or set
  `TACHYRON_DATASETS` in the terminal that starts the API and restart it.
- **Dataset unavailable or upload rejected:** Verify the registered path and
  restart the API to refresh its frozen manifest. For imports, inspect the review
  and processing messages and check format, count, and byte limits.
  [Dataset imports](dataset-imports.md#limits-and-image-acceptance)
- **Lost submission response:** Use **Retry same submission** for an uncertain
  benchmark. The dashboard retains the request and idempotency key in the current
  tab. For an uncertain operational submission, confirm its status before using
  **Allow a new submission**. [Operational submission recovery](operational-telemetry.md#live-worker-monitor)
- **Reuse reports insufficient capacity:** Reuse estimates memory conservatively.
  Free resources before retrying or choose fewer workers in Manual mode.
- **Worker observations missing:** Inspect the coverage note. Slow or interrupted
  polling can miss part of the retained event window. After snapshots expire or
  the API restarts, inspect the local operational receipts.
  [Snapshot and receipt recovery](operational-telemetry.md#inspect-persisted-receipts)

## Frontend development

The app uses React, TypeScript, Vite, Tailwind and Chart.js. `apps/web/src/app/`
composes the workspace. Features own their request lifecycles and use runtime
decoders in `src/api/`. Chart components consume server evidence and release
their Chart.js instances on unmount. Results remain available in an accessible
table if chart rendering fails. The frontend keeps the registered dataset and
worker-inspection selection across views. Benchmark and operational state remain
independent.

### State ownership

- [`useWorkspace`](../apps/web/src/app/useWorkspace.ts) composes navigation,
  catalog, benchmark recovery, history, and health. Keep job transitions with
  the owning feature so navigating between views preserves active requests.
  [`useNavigation`](../apps/web/src/components/useNavigation.ts) owns the hash
  routes, including links to one experiment and its worker results.
- [`useJob`](../apps/web/src/features/benchmarks/hooks/useJob.ts) owns benchmark
  submission and polling. An unconfirmed submission can be replayed with its
  original body and idempotency key. [`useHistory`](../apps/web/src/features/history/hooks/useHistory.ts)
  owns retained list/detail requests and aborts superseded reads when the
  selection changes.
- [`useOperationalExecution`](../apps/web/src/features/operations/useOperationalExecution.ts)
  owns local admission state. A lost response can leave admission uncertain.
  The dashboard keeps that state for reconciliation because an operational POST
  cannot be safely replayed. [`useOperationMonitor`](../apps/web/src/features/operations/useOperationMonitor.ts)
  owns the per-run polling session and reconciles event windows from verified snapshots.
- [`useDatasetImport`](../apps/web/src/features/datasets/hooks/useDatasetImport.ts)
  owns preparation, upload and recovery. The hashing worker has one preparation
  owner and is released before upload. Registration becomes selectable after the
  API confirms READY. [Import protocol](dataset-imports.md#protocol)

Keep abort and timer cleanup with the feature that owns a polling session. A
browser abort stops the client from waiting or applying a response. Cancellation of
accepted server work uses the feature's explicit API request. Keep wire checks
in the [client and decoders](../apps/web/src/api) and use server-provided metrics
in charts and tables so partial results stay identifiable.

### Browser tooling

Run the frontend quality checks and browser suite in the
[contributor guide](quality.md#local-commands). Playwright uses a production
preview on 4174 and a real isolated API on 8001. Its functional datasets and
fault injection belong to the test server. Tests keep synthetic contract fixtures
separate from measured evidence. Open the local HTML report from `apps/web/`:

```powershell
npx playwright show-report
```

Lighthouse uses a fresh API on 8001 and a production preview on 4173. Run it
from `apps/web/` after installing Chromium. It measures the empty application
with the API online. Scores are advisory. The runner writes a unique report
directory for each invocation. [Lighthouse workflow](../.github/workflows/lighthouse.yml)
