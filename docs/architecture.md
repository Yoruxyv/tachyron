# Tachyron architecture

The optional [remote worker transport](remote-workers.md) runs as a separate,
explicitly enabled one-batch listener on its supported Linux runtime.

Tachyron is a single-host tool for processing local image datasets and measuring
the effect of process-worker counts. The CLI and loopback API use the same Python
processing code. The dashboard submits work and presents server evidence. Its
browser worker prepares folder imports by hashing originals.

[Contributor setup](../CONTRIBUTING.md) · [API reference](api.md) · [Dashboard guide](dashboard.md) · [Quality guide](quality.md)

## Repository map

Paths in the backend rows are relative to [`apps/server/tachyron`](../apps/server/tachyron).

| Owner                                                                                                                 | Responsibility                                                                                                                                                                                                       |
| --------------------------------------------------------------------------------------------------------------------- | -------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `cli.py`, `benchmark_cli.py`, `execution/cli.py`                                                                      | Entry points for `tachyron-process`, `tachyron-benchmark`, and `tachyron-execute`. CLI handlers translate input, outcomes, and errors for shell callers.                                                             |
| `api.py`, `request_security.py`, `settings.py`                                                                        | FastAPI setup, lifespan and error mapping, loopback request checks, and operator settings.                                                                                                                           |
| `jobs/`, `persistence.py`                                                                                             | HTTP benchmark and operational requests, coordinator admission and shutdown, and the SQLite benchmark history store. The import router lives in `imports/routes.py`.                                                 |
| `processing/`                                                                                                         | Frozen manifests, safe input reads, Pillow transforms, sequential execution, and output publication.                                                                                                                 |
| `workers/`                                                                                                            | Bounded spawn executors, startup ownership, cleanup, Windows Job Objects, POSIX parent-death handling, and worker-event transport.                                                                                   |
| `benchmarking/`                                                                                                       | Plans, capacity checks, timing, sampled resources, output parity, provenance, statistics, and versioned exports.                                                                                                     |
| `execution/`                                                                                                          | Manual, Adaptive, and Reuse runs, receipt validation, live state, telemetry artifacts, and shareable diagnostics. `calibration.py` owns selection rules and `adaptive_storage.py` validates their retained evidence. |
| `imports/`                                                                                                            | Upload framing, the supervised import helper, filesystem validation, and the separate SQLite dataset catalog.                                                                                                        |
| [`apps/web/src`](../apps/web/src)                                                                                     | `app/` composes the workspace, `features/` owns user-facing lifecycles, `api/` decodes responses, and `components/` houses shared controls.                                                                          |
| [`apps/server/tests`](../apps/server/tests), [`apps/web/tests`](../apps/web/tests), [`apps/web/e2e`](../apps/web/e2e) | Backend contracts and real spawn regressions, frontend logic and components, and browser workflows against an isolated test API.                                                                                     |
| [`scripts`](../scripts), [`apps/web/scripts`](../apps/web/scripts), [`.github/workflows`](../.github/workflows)       | Text validation, frontend import and bundle checks, browser support tooling, and hosted workflows.                                                                                                                   |

Keep HTTP, UI, and CLI concerns at the edges. Processing owns the image contract
without an HTTP or database dependency. Worker executors invoke processing and
leave comparison statistics and operational receipt interpretation to their callers.

### Backend entry points

Each [installed command](../apps/server/pyproject.toml) has a CLI module that owns
argument parsing, shell exit status, and public error messages. The API calls
the same runners and maps outcomes to HTTP responses or job states. When changing
a shared result, check each caller's presentation and failure contract.

- [`tachyron-process`](../apps/server/tachyron/cli.py) runs the processing batch
  directly or through a pool. Its completion report accounts for every input.
  [Image contract and Python usage](processing.md#python-usage-and-module-ownership)
- [`tachyron-benchmark`](../apps/server/tachyron/benchmark_cli.py) builds a
  comparison or validates saved `runs.json` before recomputing exports. Its core
  runner also serves HTTP benchmark jobs. [Benchmark CLI](benchmarking.md#cli-and-python-usage)
- [`tachyron-execute`](../apps/server/tachyron/execution/cli.py) runs Manual,
  Adaptive, and Reuse workloads or reads existing evidence. Its diagnostic export
  uses a bounded, shareable summary. [Run and inspect](local-execution.md#run-and-inspect)

## Runtime overview

```mermaid
flowchart TD
    Dashboard["React dashboard"] -->|"same-origin HTTP via Vite"| API["Loopback FastAPI"]
    API --> Coordinator["Coordinator: admission and lifecycle"]
    Coordinator --> Bench["Benchmark runner"]
    Coordinator --> Execute["Manual / Adaptive / Reuse"]
    Coordinator --> Import["Dataset import session and helper"]
    Coordinator --> History[("SQLite benchmark history")]
    Import --> Catalog[("Managed files and SQLite catalog")]
    ProcessCLI["tachyron-process"] --> Processing["Manifest and Pillow pipeline"]
    BenchmarkCLI["tachyron-benchmark"] --> Bench
    ExecutionCLI["tachyron-execute"] --> Execute
    Bench -->|"direct sequential"| Processing
    Bench --> Pool["Bounded spawn pools"]
    Execute --> Pool
    Pool --> Processing
    Bench --> Exports["Benchmark JSON and CSV"]
    Execute --> Receipts["Operational receipts and telemetry"]
```

The API maps operator-configured dataset IDs to frozen environment manifests or
committed catalog entries. Browser uploads send file contents and validated
relative names. API clients select a dataset ID. Local CLI callers supply input
and output paths and receive filesystem and workload validation at the core
boundary. See the [request boundary](api.md#local-request-boundary) and
[processing trust boundaries](processing.md#resource-and-trust-boundaries).

### Admission and shutdown

The FastAPI lifespan starts one coordinator for its history directory. The
coordinator opens storage, settles unfinished receipts, freezes configured
dataset manifests, and starts a consumer thread before serving. Its condition
lock serializes admission. Benchmarks can wait in a bounded queue. An operational
run uses the same consumer and requires the workload slot to be free. Imports
reserve that slot before starting their own supervised helper.

The cooperative account-wide lock coordinates participating benchmark,
operational, and import workloads across local processes. Worker containment is
separate from that admission lock. On shutdown the coordinator stops admission,
cancels waiting work, requests active cancellation, settles import ownership,
and joins its consumer before closing storage. The
[owned-thread helper](../apps/server/tachyron/_owned_thread.py) keeps waiting on
its executor future through repeated cancellation. Once the future settles, it
re-raises the first `CancelledError` and chains any work or cleanup failures.
Raising inside the wait loop could let the caller finish while the thread still
owns cleanup. See [API recovery](api.md#storage-restart-and-autoreload)
and [import lock ordering](dataset-imports.md#lifecycle-locks-and-recovery).

### Image processing and process ownership

The ordered manifest carries relative paths, byte sizes, and content hashes.
Processing revalidates input bytes, applies orientation and image safeguards,
and publishes resized grayscale PNGs into an exclusively created directory.
Direct sequential execution calls that pipeline in the controller process. Pools
send the same manifest entries to spawn-compatible workers. The parent bounds
outstanding submissions and owns result collection and shutdown. Expected image
errors produce failed outcomes. Worker or controller failures can leave partial
evidence.

Windows uses a controller-owned kill-on-close Job Object per worker. POSIX
workers create private process groups and observe their controller's sentinel.
Cooperative cancellation stops additional work at the relevant boundary and
drains dispatched work. The details differ between a benchmark batch and an
operational run with per-image acknowledgement. See the [worker lifecycle](workers.md#ownership-failure-and-shutdown)
and [operational outcomes](local-execution.md#outcomes-and-interruption).

The [batch pool](../apps/server/tachyron/workers/__init__.py) returns a completed
batch to its caller. The [operational pool](../apps/server/tachyron/workers/operational.py)
validates replies in the controller and passes each accepted outcome to the
receipt writer. Only receipt publication acknowledges an outcome durably. A
successful cancellation of a pending future proves its work never ran, while
an attempted submission with no outcome can remain unknown. Preserve these
distinctions when changing exception handling or collecting worker exit evidence.

## Benchmark flow

```mermaid
sequenceDiagram
    participant D as Dashboard
    participant A as API and coordinator
    participant S as History store
    participant B as Benchmark runner
    D->>A: POST job with dataset ID and idempotency key
    A->>S: Commit queued job
    A-->>D: 202 and job ID
    par Consumer execution
        A->>B: Execute the frozen plan
        loop Planned batch
            B->>B: Time direct execution or a process pool
            B->>B: Verify decoded outputs for v3 outside the timer
            B-->>A: Report retained batch evidence
            A->>S: Commit progress
        end
        B-->>A: Return complete or partial evidence
        A->>S: Commit terminal state and available result
    and Browser polling
        loop Until terminal or polling pauses
            D->>A: Read job status
            A-->>D: Return validated snapshot
        end
    end
    D->>A: Read saved history
    A-->>D: Return retained metrics if available
```

The CLI enters the benchmark runner directly and writes portable exports. The
API also stores progress and retained results in SQLite. A `202` acknowledges
admission. Status and history reads establish later outcomes.

| Version | Configuration and baseline                                                                                                                                                                          |
| ------- | --------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| v1      | Fixed 1/2/4/8 process pools. The one-worker pool supplies the baseline.                                                                                                                             |
| v2      | Custom process-worker counts with the one-worker baseline only when it was measured completely.                                                                                                     |
| v3      | Direct sequential execution plus process pools. Sequential uses `workers: 0` in evidence, supplies the baseline, and has undefined parallel efficiency. This version records decoded-output parity. |

The runner records warm-ups separately and calculates statistics from measured
repetitions. Elapsed time covers the processing call, including pool startup
and shutdown for pooled work. Parity compares decoded pixels, dimensions, and
output coverage with the on-host sequential reference outside the timer.
Throughput uses successful images per second. Speedup divides the mean baseline
duration by the mean configuration duration. Pool efficiency divides speedup
by the requested worker count. CPU and peak RSS come from sampled processes.
See [timing and methodology](benchmarking.md#timing-and-experiment-schedule),
[v3 verification](benchmarking.md#sequential-comparison-v3), and
[statistics and provenance](benchmarking.md#statistics-and-provenance).

Follow [`benchmarking/runner.py`](../apps/server/tachyron/benchmarking/runner.py)
for batch ownership and publication. It writes each batch record before invoking
the progress callback. [`parity.py`](../apps/server/tachyron/benchmarking/parity.py)
observes output files, while [`stats.py`](../apps/server/tachyron/benchmarking/stats.py)
validates the resulting evidence against the plan and computes summaries.
[`exports.py`](../apps/server/tachyron/benchmarking/exports.py) loads retained
runs and sends them through the same validation path. Its field decoders in
[`evidence.py`](../apps/server/tachyron/benchmarking/evidence.py) also serve
operational receipt readers. Put checks for fresh and saved benchmarks at their
shared validation boundary.

## Operational flows

- **Manual** admits an explicit worker count for one complete workload. Each
  acknowledged outcome has an owned receipt. Without terminal evidence the
  inspector reports `UNCONFIRMED` and retains the distinction between known
  outcomes and unknown work. [Local execution](local-execution.md)
- **Adaptive** bounds profiling and sample trials, applies the recorded policy,
  and rechecks resources before the full run. The primary receipt links trial
  and final execution evidence. The timing footer completes publication.
  Inconclusive evidence can yield a fallback. [Calibration and receipts](adaptive-execution.md)
- **Reuse** validates the recorded measured selection, linked execution context,
  current manifest and runtime, and capacity. It runs the recorded transform
  and worker count in the fixed engine. [Reuse requirements](adaptive-execution.md#reuse-a-measured-selection)
- **Import** starts with a browser review and one dedicated hashing worker. Its
  owner releases the worker before upload. The API attaches the durable import
  identity before helper startup, streams and validates content, and publishes
  the dataset and READY receipt together in the catalog. Recovery uses that
  receipt after a lost response. [Import protocol and recovery](dataset-imports.md)

[`adaptive.py`](../apps/server/tachyron/execution/adaptive.py) owns the workflow
and publication order. [`calibration.py`](../apps/server/tachyron/execution/calibration.py)
owns the policy and selection calculations used to validate that workflow later.
[`adaptive_storage.py`](../apps/server/tachyron/execution/adaptive_storage.py)
validates persisted reports with the policy recorded by their method version.
[`reuse.py`](../apps/server/tachyron/execution/reuse.py) additionally requires
linked execution contexts and checks current capacity before dispatch. A report
can be valid for inspection without qualifying for reuse.

Live monitoring uses bounded, sequenced worker observations. The dashboard
polls and reconciles against authoritative snapshot counts. Event eviction,
transport gaps, and receipt acknowledgement describe different evidence.
Live snapshots can expire or disappear after restart. Use the local receipt
inspector for persisted results, and export a shareable diagnostic summary when
paths, dataset identities, and raw events should stay private. Error codes and
observed exits support investigation within the available evidence. See
[live telemetry](operational-telemetry.md) and [shareable diagnostics](local-execution.md#shareable-failure-diagnostics).

[`execution/live.py`](../apps/server/tachyron/execution/live.py) owns snapshot
updates. [`telemetry_storage.py`](../apps/server/tachyron/execution/telemetry_storage.py)
checks retained observations against the execution receipt, and
[`diagnostics.py`](../apps/server/tachyron/execution/diagnostics.py) projects
bounded evidence into the CLI and API diagnostic summaries. Keep private event
details and unsupported failure attributions outside that export boundary.

## State and recovery

[`jobs/coordinator.py`](../apps/server/tachyron/jobs/coordinator.py) owns benchmark
admission, workload scheduling and state transitions.
[`persistence.py`](../apps/server/tachyron/persistence.py) owns history transactions
and validation when reading stored results. For contract changes, trace the
route, state transition and stored representation together.

| State owner                 | Recovery boundary                                                                                                                                                                                                                                                                                        |
| --------------------------- | -------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `history.sqlite3`           | Durable benchmark job, progress, idempotency key, and available terminal metrics. Startup marks unfinished jobs `FAILED` with `server_interrupted`. Retained exports are separate files.                                                                                                                 |
| Managed catalog and objects | Durable import receipt, UUID/digest binding, frozen manifest, and committed dataset files. Recovery settles unfinished operations after checking helper and directory identity.                                                                                                                          |
| Per-run execution directory | Admission, outcomes, terminal and optional telemetry receipts. Adaptive runs retain their linked trials and publication timing. Inspect these after controller loss or live-snapshot expiry.                                                                                                             |
| Browser `sessionStorage`    | Current-tab recovery hints. Benchmarks can retry the same request/key after uncertain acceptance. A definitive status 404 clears the matching saved ID. The import hook retains the operation ID for lookup, while operational submissions require explicit reconciliation when acceptance is uncertain. |

Benchmarks, operational runs, and imports have distinct acceptance contracts.
An operational `503 coordinator_unavailable` from submission is a known refusal
before a run is reserved. Ambiguous transport failures leave acceptance
unconfirmed. Import recovery checks the existing operation with its original
identity. For API failures, expose stable codes and keep local paths and internal
exception text out of responses. [HTTP errors](api.md#http-contract) ·
[Import idempotency and protocol](dataset-imports.md#protocol) ·
[Operational submission recovery](operational-telemetry.md#live-worker-monitor)

## Configuration and limits

| Owner                                                                           | Policy                                                                                                                                                                                                                                                |
| ------------------------------------------------------------------------------- | ----------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `settings.py` and `request_security.py`                                         | API roots and registered IDs, queue capacity, and allowed local hosts/origins. Environment settings include `TACHYRON_DATASETS`, `TACHYRON_DATA_DIR`, and `TACHYRON_DATASET_DIR`. [API setup](api.md#configure-and-run)                               |
| `processing/models.py` and `imports/models.py`                                  | Transform dimensions, decoded and compressed image limits, manifest and output limits, and upload-specific bounds. [Processing limits](processing.md#resource-and-trust-boundaries) · [Import limits](dataset-imports.md#limits-and-image-acceptance) |
| `benchmarking/models.py` and `benchmarking/capacity.py`                         | Benchmark schedule, custom pool ceiling, and static and host admission. [Custom worker comparisons](benchmarking.md#custom-worker-comparisons)                                                                                                        |
| `execution/models.py`, `execution/calibration.py`, and `execution/resources.py` | Operational limits, calibration budgets, and current resource observations. Capacity estimates can change before dispatch. [Adaptive feasibility](adaptive-execution.md#feasibility-observations)                                                     |
| [`apps/web/vite.config.ts`](../apps/web/vite.config.ts)                         | Frontend loopback server and API proxy target. `TACHYRON_API_URL` controls the development proxy destination. [Dashboard setup](dashboard.md#run-locally)                                                                                             |

## Verification and delivery

Use deterministic tests for contract and lifecycle boundaries, real spawn tests
for process behavior, and browser tests for the user workflow. The backend
matrix exercises the supported Python versions on Windows and Ubuntu and smoke
tests a wheel and source distribution outside the checkout. Frontend gates
build and test the dashboard. Repository text, local links, workflow lint, and
security checks feed the aggregate Quality gate. CodeScene runs separately.
Lighthouse reports are advisory, and external links use a separate workflow.
The hosted workflows validate builds and retain test artifacts. Running the
dashboard and publishing releases are separate operator workflows.
[Contribution workflow](../CONTRIBUTING.md#submit-a-change) · [CI details](quality.md#workflows)
