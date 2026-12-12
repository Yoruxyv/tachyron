# Standalone onboarding audit

**10 December 2026 · [Onboarding issue #93](https://github.com/Yoruxyv/tachyron/issues/93)**

Tested product revision: `77563cfe2f2101fb69470584d482b342dd39332e`.

**Status: awaiting a first-time user.** The checked items below are Playwright
observations. No participant session has been recorded.

## Acceptance checklist

- [ ] Have someone who has never used Tachyron start from the public
      [Quickstart](../../README.md#quickstart) with a fresh checkout and browser
      profile. Ask them to import a dataset, choose Manual or Benchmark, and find
      the saved result. Record their platform, revision, steps, run ID, and any
      instructions they needed help with. Ask “What does this result tell you?”
      and record their answer in their own words. File confirmed behavior
      problems separately and link them here.
- [x] Use a fresh checkout and browser profile on a documented platform. The
      public clone was clean and pinned to the tested revision. The Windows/NTFS
      native session started with an empty catalog and no cookies or site storage.
- [x] Record setup, dataset import, execution mode, completion, and retained
      inspection. A two-image Manual run and a sequential-versus-one-worker
      Benchmark completed. Both results were readable after an API restart.
- [x] Record clarifications and reproducible failures. The guide clarifications
      and the repeated resource refusal are recorded below. The refusal matched
      the documented policy; no separate product defect was confirmed.

## Platform and setup

Windows 11 x64, build 26300, NTFS, 12 logical CPUs, 7.7 GiB RAM. CPython 3.13.9,
uv 0.11.32, Node.js 24.18.0, npm 11.6.4, Playwright 1.64.1, and headless Chromium
156.0.8078.4. Playwright drove the browser against the actual native API and
Vite; the walkthrough used no API stubs or seeded browser state. Folder selection
used Playwright's file chooser, so this is a functional walkthrough rather than
an assessment of the OS picker or a study with a first-time participant.

Follow the README's [Native setup](../../README.md#native-setup). From a shell
with the indicated versions:

```powershell
git clone https://github.com/Yoruxyv/tachyron.git
cd tachyron
git switch --detach 77563cfe2f2101fb69470584d482b342dd39332e
git status --porcelain
```

Run the first two commands in the [two-image example](../processing.md#reproducible-example)
to make `datasets/example` before starting the API. Leave `TACHYRON_DATASETS` unset
so the initial registry is empty and the folder is registered through the browser.
From the checkout root, start the API:

```powershell
uv run --locked --project apps/server --no-dev --extra api uvicorn tachyron.api:app --host 127.0.0.1 --port 8000
```

In a second terminal at the checkout root:

```powershell
npm --prefix apps/web ci
npm --prefix apps/web run dev
```

Use a new Chromium profile and visit `http://127.0.0.1:5173`. The
[Playwright browser setup](../quality.md#local-commands) installs the browser used
for this audit; its test-server suite is separate from the native run above.
The [Docker](../docker.md#start-and-use) and distributed
[batch](../distributed-batch.md#first-run-with-the-deployment-launcher) and
[stream](../distributed-stream.md#first-run-with-the-deployment-launcher) entry
points were reviewed as startup choices. No live Compose deployment was started:
`docker version` found the Windows client, but its Docker Desktop Linux engine
was stopped on this host.

## Walkthrough and observed evidence

1. **Quick Start.** Click **Start Quick Start**, advance through the 10 steps,
   then **Finish**. The tour previewed the forms without submitting work or
   changing the URL. Finishing returned to Overview; reloading that profile
   did not reopen the tour. See [PR #50](https://github.com/Yoruxyv/tachyron/pull/50)
   for the tour and [PR #74](https://github.com/Yoruxyv/tachyron/pull/74) for the
   standalone controls and result views.
2. **Import.** Open **Experiments → Import folder** and select `datasets/example`.
   Name the dataset `Onboarding example`, check the review confirmation, and
   click **Confirm and import 2 files**. Both images were included and none
   excluded: `red.png` (12 × 8) and `blue.jpg` (8 × 12), 709 bytes in total.
   The server returned HTTP 201 and **Dataset registered** appeared. The
   picker selected `Onboarding example · 2 images` (`import-efdbf6d32c964935aa76f1cf44a0ff08`).
   Manifest SHA-256: `e1a0652d5c8fad6fdf56badc6a0679b66e66e6b7b7ed717b961d3fc756736d6d`.
3. **Manual.** Pick **Manual**, **1 worker**, and **Resize + Grayscale** at
   4 × 3 px. Choose **Start manual run**. HTTP 202 meant accepted; the monitor
   later showed **Terminal snapshot · Completed** with 2/2 acknowledged
   successes and zero failed, unknown, not-started, or pending inputs. **Detach →
   Browse retained runs** reattached to `9a4fd39b-c911-46b7-be83-f7ce6d90c27f`
   in the same API session. After restarting the API, the snapshot was gone
   (HTTP 404), as documented. The disk receipt showed both successes, and both
   outputs independently decoded as 4 × 3 grayscale PNGs.
4. **Benchmark.** On the same dataset and transform, choose **Benchmark**,
   **Quick test**, and one measured repetition per configuration. Enable
   **Compare with sequential execution** and use **Custom** worker counts `1`.
   This smaller schedule completed all four batches (two warm-ups and two
   measured batches). The comparison ID was `bbbb637f-6f68-4d5c-9161-3291f7c85603`.
5. **Retained benchmark.** Restart the API with the same checkout and use another
   new browser profile. The dataset was still registered. Open **History**,
   search for the run ID, select the row, then open **Full run identity** and
   **Open raw API evidence JSON**. The raw record returned HTTP 200 for the same
   ID. **Compare this run** opened the measured Sequential and 1W rows. The
   sequential reference checked 2/2 outputs; 6/6 planned comparisons matched.
   The direct sequential mean was the speedup baseline. Warm-ups counted toward
   batch completion and parity, but did not enter the timing statistics.
   With one measured sample per row, sample standard deviation was unavailable.
   The page marked the timings as unsuitable for performance comparisons.

To inspect the retained Manual receipt from the checkout root after restart:

```powershell
$runId = '9a4fd39b-c911-46b7-be83-f7ce6d90c27f'
uv run --locked --project apps/server --no-dev --extra api tachyron-execute inspect "results/api/operations/$runId"
```

Use the ID from your own Live Worker Monitor when repeating the walkthrough.
Manual snapshots are process-lifetime data; History stores benchmarks. See
[persisted execution receipts](../operational-telemetry.md#inspect-persisted-receipts)
for the Manual recovery path.

## Clarifications and repeatable failures

- The system `uv 0.13.7` was refused by the checkout's exact version check;
  running `uv python list --only-installed` reproduced the mismatch. Using
  `uv 0.11.32` resolved it. The installed Node 24.11.1 was also below the declared
  minimum; the audit used 24.18.0. The README now links directly to the pinned
  uv release and calls out the version check.
- Quick Start is read-only. The README now identifies the sample input, where
  to go after the tour, what confirms import, and where to inspect results.
  The Docker and benchmark guides use the observed control labels **Quick test**
  and **Compare with sequential execution**.
- Using the same two inputs and transform, replace **Custom** `1` with the
  **1 / 2** preset, leaving **Quick test**, one repetition, and sequential
  comparison enabled. Under low memory headroom, both attempts were accepted
  (HTTP 202) and then ended `FAILED · 0 / 6 batches completed` with
  `worker_capacity_unavailable`. Run IDs: `227e3dd7-6313-4126-94cd-7a37784d3e26`
  and `66c81fe0-a759-46f5-842a-8c32a4b195e9`. Windows reported about 525 MiB of
  available memory just before the repeat submission. That reading was taken
  on the host; the server checks capacity at execution time. History retained
  the failures and raw `result: null`, with no comparison coverage. This is
  the [documented schedule refusal](../benchmarking.md#custom-worker-comparisons).
  Reduce the requested pool counts or free resources before retrying; **Quick test**
  only reduces repetitions.

## Browser regression checks

The production build (`npm --prefix apps/web run build`) passed. In addition to
the native walkthrough, the scoped Playwright check exercises Quick Start,
dataset import, the saved Benchmark workflow, and fixed-worker launch and
reattachment. From `apps/web` after building and installing Chromium:

```powershell
npm run test:e2e -- e2e/quick-start.spec.ts e2e/dataset-import.spec.ts e2e/dashboard.spec.ts e2e/dashboard-execution.spec.ts --grep 'quick-start\.spec\.ts|dataset-import\.spec\.ts|dashboard\.spec\.ts|starts and automatically attaches a fixed run'
```

All 13 selected tests passed.

The first run of these four specs without the filter passed 16 of 18 tests. The
two Adaptive cases stopped with **fallback resource limit**, no admitted pool,
and zero trials. The one-worker fallback did not fit the
[resource budget](../adaptive-execution.md#feasibility-observations) on this host,
so the tests' assumptions of completed fallback or real trials were not met.
The selected onboarding path covers Manual and Benchmark. If you override
`PLAYWRIGHT_BROWSERS_PATH`, use the same value for browser installation and the
test invocation.

Repository Prettier, `python scripts/check_repository.py`, `git diff --check`,
and Lychee's offline file and anchor checks passed for the documentation changes.
