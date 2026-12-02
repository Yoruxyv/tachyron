# Tachyron Backend Agent Instructions

These instructions apply to every file under `apps/server/`. Follow any repository-root `AGENTS.md` as well. When instructions conflict, do not silently choose a weaker standard: identify the conflict and request a decision before changing policy.

## Mission and boundaries

Tachyron is a single-host image-processing and benchmarking tool. The CLI and
optional FastAPI service share the backend. Keep image correctness,
worker admission, and authoritative measurement logic in the backend.

The product's central question is whether, when, and why adding workers improves throughput and execution time relative to resource usage. An attractive API is never a substitute for trustworthy measurements.

## Engineering decision protocol

1. Inspect relevant code, tests, configuration, and the active implementation phase before editing.
2. Explain the problem and compare reasonable options; assess data ownership, coupling, failure modes, Windows compatibility, and future divergence.
3. **KEEP / DEFER / REJECT** are valid decisions. Do not invent work just because an instruction mentions a possible abstraction or technology.
4. Make the smallest coherent change that satisfies an accepted requirement. Avoid framework-heavy solutions, speculative adapters, and unrelated refactors.
5. Preserve behavior unless the task explicitly requests a change; test important normal and failure paths.
6. Never silently modify tool configurations, suppress failing checks, edit generated results, or claim a test was run when it was not.
7. Do not commit, push, merge, or publish without the user's explicit instruction.

## Architecture and responsibilities

- `tachyron/processing/` owns manifests, image validation, Pillow transformations, and output publication.
- `tachyron/workers/` owns bounded process pools and worker observations. Keep worker callables top-level and picklable for `spawn`.
- `tachyron/benchmarking/` owns experiments, parity, exports, and statistics. Process-tree CPU and memory sampling lives in `benchmarking/monitoring.py`.
- `tachyron/execution/` owns Manual, Adaptive, and Reuse execution and the associated receipts, telemetry, and diagnostics.
- `tachyron/imports/` owns the upload protocol, helper supervision, and managed dataset catalog.
- `tachyron/api.py` owns FastAPI startup, shutdown, and error mapping. `jobs/` handles workload admission and HTTP jobs. `persistence.py` owns SQLite benchmark history.
- `tachyron/cli.py`, `benchmark_cli.py`, and `execution/cli.py` translate their respective console contracts and call the backend core.

See the [architecture map](../../docs/architecture.md) for runtime flows and
ownership boundaries.

Keep dependencies directed inward: routes and CLI orchestrate services; services use focused interfaces; processing code does not import FastAPI, SQLite, or frontend concerns. Prefer direct dependencies over unnecessary dependency-injection layers. Never construct a process pool at module import time.

## Python quality: strict by default

- Target Python **3.11+**; the configured Ruff target is `py311`.
- Use `uv` and the checked-in `apps/server/uv.lock`. Keep dependency sets minimal and locked.
- Treat the repository-root `ruff.toml` as the **single source of truth** for Ruff. Adopt the supplied strict policy: `required-version = ">=0.16.3,<0.17"`, `cache-dir = ".cache/ruff"`, `extend-exclude = [".cache"]`, `line-length = 88`, `target-version = "py311"`, `preview = true`, `explicit-preview-rules = true`, and broad ignore **only** `E501`.
- Preserve the requested Ruff rule groups: `A, ARG, ASYNC, B, BLE, C4, C90, CPY001, DTZ, E, F, G, I, LOG, N, PERF, PGH, PIE, PLC, PLE, PLW, PTH, PT, RET, RSE, RUF, RUF069, S, SIM, T10, T20, TRY004, TRY201, TRY203, TRY400, TRY401, UP, W`.
- Preserve copyright author `Hans Valerie`, McCabe `max-complexity = 15`, spaces, automatic line endings, and double quotes. The configured first-party imports are `tachyron` and `tests`.
- Preserve the existing test-only `S101`, `ARG001`, `ARG002`, and `ARG005` exceptions. Prefer a code fix over suppression and justify each additional exception.
- Use complete type annotations for public functions, return values, collections, and domain contracts. Prefer small immutable dataclasses / typed models where helpful.
- Follow **Google-style docstrings** for nontrivial public modules, functions, and classes; document `Args`, `Returns`, `Raises` when relevant. Do not add meaningless boilerplate to obvious one-line helpers.
- Log operational events with `logging`, not `print` in backend service code. Print is acceptable for purposeful CLI output, subject to reviewed lint policy.
- Use structured errors and preserve exception causes. Never catch broadly just to return success or fabricated metrics.

### Pyright

Use the repository-root `pyrightconfig.json` and its configured backend virtual
environment. Preserve `typeCheckingMode: "standard"` and the following error-level diagnostics:

`reportDeprecated`, `reportUnreachable`, `reportMissingTypeArgument`, `reportMissingParameterType`, `reportUnknownParameterType`, `reportUnknownArgumentType`, `reportUnknownMemberType`, `reportUnknownVariableType`, `reportImplicitOverride`, `reportUnnecessaryTypeIgnoreComment`.

Avoid blanket `type: ignore`, `Any`, or file exclusions to bypass typing. Narrow casts or ignores require a technical explanation.

## Benchmark correctness: non-negotiable

- Compare worker configurations with **identical ordered dataset, transformations, output format, environment, and workload**.
- Record dataset provenance (manifest/hash, image count, resolution/byte-size summary), code/config version, hardware, Python version, run identifier, timestamps, and requested/actual workers.
- Execute **one warm-up** plus **five measured repetitions** per worker setting unless a documented experiment explicitly overrides this. Record every repetition; calculate aggregates from raw runs, never from rounded or invented values.
- Measure wall-clock elapsed time with `time.perf_counter()`. Define the timing boundaries and include consistent input decode/output writes across worker counts.
- Compute processing throughput as **successfully processed images / elapsed seconds**. Explicitly report failures and incomplete work; do not mark a partial run as equivalent to a successful run.
- Compute speedup from mean baseline time divided by mean configuration time. The baseline is a one-worker pool in v1/v2 and direct sequential execution in v3. Pool efficiency divides speedup by the requested worker count and expresses it as a percentage. Sequential efficiency is unavailable. Preserve unavailable ratios and theoretical ideal labels.
- CPU and RAM sampling must state **which processes** are included (ideally parent + worker descendants), sampling interval, normalization/denominator, aggregation method, and peak interpretation. A child-process exit must not silently corrupt measurements. Account for sampler cost.
- Differentiate processing throughput (images/s) from HTTP API throughput (requests/s); they are never interchangeable.
- Do not change algorithms, output fidelity, concurrency, or cache conditions between comparison runs. Where OS caches, disk I/O, heat, or CPU contention may affect results, disclose limitations rather than claiming proof of causation.
- Benchmark output must be traceable to real execution. Example/demo numbers are labeled simulated and never served as measured results.

## Concurrency, safety, and lifecycle

- Set upper bounds for dataset size, individual images, queue depth, active jobs, worker counts, and memory-related risks; reject excess work explicitly.
- Validate registered dataset identifiers, canonicalize paths, prevent traversal/symlink escape, and use safe output directories. Do not execute user-provided commands or arbitrarily access local file paths.
- Apply Pillow decompression-bomb safeguards, file-type validation, and explicit corrupted-image handling.
- For FastAPI, keep CPU-intensive work outside the event loop. A `202 Accepted` response means the job was **queued**, not completed. Supply honest status/progress and terminal failure states; define overload (e.g. `429`/`503`) and bounded queue semantics.
- Use explicit pool ownership, cleanup, shutdown, cancellation semantics, and exception propagation. Never claim already-running process tasks can always be cancelled instantly.
- Do not run competing benchmark workloads concurrently if they would contaminate comparisons, unless isolation is a tested design requirement.
- Treat SQLite schema changes as migrations; preserve user history and do not delete results implicitly.
- External services (Redis, Celery, Kubernetes, multi-host workers) are **out of scope** unless justified by an accepted phase and validated benefit.

## Testing and CI requirements

Add or update tests with each behavior change. At minimum cover:

- output dimensions, format, operation determinism, and corrupted/unsupported images;
- 1/2/4/8-worker operation, full task accounting, no duplicated/missing outputs;
- worker exceptions, failed jobs, queue limits, invalid inputs, cleanup, and Windows spawn behavior where testable;
- timing/math invariants, throughput, speedup, efficiency, zero-success/zero-time safeguards;
- job lifecycle, `202` semantics, status polling, incomplete-metrics responses, overload and persistence;
- concurrency and regression edge cases with deterministic, lightweight fixtures.

Use `pytest` and FastAPI test clients where appropriate. Keep tests independent
of paid providers, network connectivity, and large private datasets. The
backend CI matrix runs ordinary tests, `spawn` tests, and installed-package
checks on Linux and Windows. Use the
[root commands](../../docs/quality.md#local-commands) for local validation and
report skipped or unavailable checks explicitly. Keep every required CI gate.
Use the repository-level Lychee and frontend E2E checks for their respective
contracts. Keep performance measurements separate from unit-test timing gates.

## Definition of a completed change

Before declaring a phase complete, report: files changed, architectural decisions and deferred alternatives, user-visible behavior, tests run with outcomes, notable risks, documentation/configuration updates, and any unverified claims. Inspect the complete diff and check for secrets or generated data. Ask before moving to the next phase when the user has requested phase-by-phase delivery.
