# Contributing to Tachyron

Start with the [architecture map](docs/architecture.md) to find the owner of the
behavior you want to change. The [quality guide](docs/quality.md) lists the
checked-in tools, full commands, and hosted gates. Changes to measurement,
storage, or request contracts should travel with their reference documentation
and compatibility checks.

## Set up a development checkout

Use Git, CPython 3.11–3.14, uv 0.11.32, and, for frontend work, Node 24.18.0 or
later in the 24.x series with npm 11.6.4. Run these commands from the repository
root after cloning. If you need a fork to push branches, fork the repository
first and clone the fork. The backend `dev` extra includes the API dependencies
and development checks. The backend-only CLI needs only the base package.

```sh
uv sync --locked --project apps/server --extra dev
npm --prefix apps/web ci
```

Use `npm.cmd` in PowerShell if execution policy blocks the npm script. For VS
Code, [select the backend interpreter](docs/quality.md#vs-code-interpreter) after
syncing. The root Ruff and Pyright configurations apply from the checkout root.

Start the API and the frontend in separate terminals from the root.

```sh
uv run --locked --project apps/server --extra dev uvicorn tachyron.api:app --host 127.0.0.1 --port 8000
npm --prefix apps/web run dev
```

Open the local dashboard on port 5173. Vite proxies `/health` and `/api` to the
loopback API on port 8000. Follow the [dashboard guide](docs/dashboard.md#run-locally)
for dataset setup, or use the [two-image example](docs/processing.md#reproducible-example)
to exercise the CLI. Use a fresh output directory beneath an existing parent on
a local filesystem that supports hard links. Keep API history, managed imports,
and inputs in separate directories.

## Trace a change through the code

Start at the boundary whose caller observes the change. For a CLI option, read
the entry point and shared runner before changing argument or exit handling. For
an API response, follow the route through admission or storage, then check the
dashboard decoder and the feature that consumes it. The
[runtime map](docs/architecture.md#runtime-overview) links these paths and the
reference pages that define their behavior.

Place cross-module explanations in the existing reference guide. Use Google-style
Python docstrings and JSDoc or TSDoc for local contracts that need to be visible at
the call site, such as cancellation ownership or the meaning of partial results.
Document only the arguments, returns, or exceptions that need explanation. Even
Python comment and docstring edits inside the installed `tachyron` package change
the fingerprint checked by calibration reuse. Prefer the guide for explanations
that do not need to live beside the code.
[Calibration compatibility](docs/adaptive-execution.md#reuse-a-measured-selection)

## Match checks to the change

| Change                                      | Start here                                                                                                                                                                                                         |
| ------------------------------------------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------ |
| Python logic or data validation             | Run the affected pytest files, Ruff, and root Pyright. Cover failure paths and historical evidence where the contract expects it.                                                                                  |
| Process startup, cancellation, or packaging | Include the affected `spawn` tests and use the [installed-package probe](docs/quality.md#workflows). Check Windows as well as Linux for platform-specific changes.                                                 |
| Request or dashboard behavior               | Check backend route tests and frontend decoder or hook tests together. Use browser tests for real upload, navigation, focus, and layout.                                                                           |
| Measurement or output parity                | Use a controlled workload and record the schema, baseline, host, manifest, and transform. Tiny runs exercise correctness. Use the [benchmark methodology](docs/benchmarking.md) to design performance comparisons. |
| Documentation                               | Check formatting, local links and anchors, and repository text. Include `CONTRIBUTING.md` and edited `AGENTS.md` files in the local link check.                                                                    |

Examples for selecting a test from the repository root:

```sh
uv run --locked --project apps/server pytest apps/server/tests/test_benchmark_exports.py -q
uv run --locked --project apps/server pytest apps/server/tests/test_worker_lifetime.py -m spawn -q
npm --prefix apps/web run test:unit -- tests/useDatasetImport.test.ts
```

The [local check commands](docs/quality.md#local-commands) cover linting, typing,
builds, and browser setup. Playwright starts its own API on port 8001 and preview
on 4174. Stop any test service you already own on those ports before running
the suite. Lighthouse uses port 8001 and preview port 4173 for its separate
advisory audit.

## Submit a change

1. Start from current `main` on a conventional branch such as
   `fix/receipt-validation` or `docs/worker-lifecycle`. Keep the changes focused.
2. Preserve public options, error codes, receipt schemas, and measurement
   boundaries unless the change explicitly revises their contract. Follow the
   applicable [backend](apps/server/AGENTS.md) or [frontend](apps/web/AGENTS.md)
   guidance when editing code.
3. Use a Conventional Commit title like `fix(launcher): preserve pending receipts`.
   Follow the [PR title convention](docs/quality.md#workflows) and use the
   [pull request template](.github/PULL_REQUEST_TEMPLATE.md). Include
   exact verification commands, results, and any platform or data limitations.
   Disclose material AI assistance as the template requests.
4. Open the PR against `main` and inspect hosted logs for failures. The aggregate
   Quality gate reports the state of its prerequisites. CodeScene has a separate
   gate for changed code. See the [workflow and gate guide](docs/quality.md#workflows).

Keep generated reports, private paths, credentials, and personal datasets out
of commits and issue attachments. When reporting a worker failure, include the
platform, Python version, command, error code, and a minimal shareable workload
if available. Use the [shareable diagnostic export](docs/local-execution.md#shareable-failure-diagnostics)
when a run contains local data.

## Troubleshoot the development environment

- **Editor imports disagree with CI.** Compare the VS Code interpreter with the
  executable printed by `uv` and run the configured Pyright command. A moved
  checkout can leave the editor using a stale interpreter path.
- **The dashboard cannot reach the API.** Check the API terminal and
  `/health` on port 8000. A health response confirms liveness. Fetch the dataset
  list or job status separately to verify those services. For a different API
  port, set `TACHYRON_API_URL` before starting Vite.
- **A dataset changed after registration.** Restart the API to refresh
  environment-registered manifests. Import a new folder revision under a new
  registration when managed content changes.
- **A previous process still owns storage.** Let the original API finish
  shutdown before reusing its history directory. Use one Uvicorn worker and a
  short Windows path if dependency loading reports a path-length error.

See [dashboard troubleshooting](docs/dashboard.md#troubleshooting) for lost
submission responses, evicted observations, and calibration admission errors.
