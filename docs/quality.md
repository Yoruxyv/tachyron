# Contributor quality guide

For setup and the PR workflow, start with [CONTRIBUTING.md](../CONTRIBUTING.md).
Use the [architecture map](architecture.md) to find the code and tests for a
particular runtime boundary.

## Tool ownership

The repository uses `apps/server/` and `apps/web/`; there is one Python project and
one npm dependency root. Root `ruff.toml` and `pyrightconfig.json` govern Python
source, tests, and repository scripts. Do not create nested overrides.

- Ruff owns Python linting/formatting and supported TOML formatting.
- Pyright preserves the configured error-level diagnostics and targets Python 3.11.
- Prettier owns TypeScript, TSX, JavaScript, CSS, HTML, JSON, Markdown, and YAML.
- ESLint owns frontend correctness, accessibility, hooks, typed promises, and import
  restrictions. Its rules remain intact; formatting does not run through ESLint.
- `.editorconfig` supplies UTF-8, LF, final-newline, and indentation guidance.
  `.gitattributes` retains Git's LF checkout policy and binary image declarations.

Prettier is pinned in `apps/web/package-lock.json`, with no root npm manifest.
Its commands explicitly load both root ignore files, covering the entire repository
while leaving dependencies, generated output, Python, TOML, and lockfiles alone.

The frontend uses the maintained [ESLint 10 release line](https://eslint.org/version-support/).
The project's Node 24 pin meets ESLint 10's engine requirement. The published
`eslint-plugin-react` and `eslint-plugin-jsx-a11y` releases cap their ESLint
peer ranges at version 9. The pinned [React fork](https://github.com/ouka-lab/eslint-plugin-react)
and [JSX accessibility fork](https://github.com/eslint-community/eslint-plugin-jsx-a11y-x)
declare ESLint 10 support and retain the corresponding rule families. Accessibility
rule IDs use the `jsx-a11y-x/` prefix, including existing line-scoped exceptions.

When updating lint dependencies, verify published engine and peer ranges, install
from the lockfile, and compare effective configs and representative violations.
TypeScript 6.0.3 remains within typescript-eslint's supported `<6.1` range.

Pillow 13's `resize` annotation references an undefined optional NumPy alias when
NumPy is absent. Two narrowly scoped `reportUnknownMemberType` comments cover the
typed tuple calls in processing and its pixel-reference test. They preserve all
argument/return checking and the root policy; NumPy is not installed just for a
third-party annotation. Revisit these comments when Pillow corrects its alias.

## Local commands

Use uv 0.11.32, Node 24.18.0, and npm 11.6.4. From the repository root:

```powershell
uv sync --locked --project apps/server --extra dev
npm --prefix apps/web ci
uv run --locked --project apps/server ruff check .
uv run --locked --project apps/server ruff format --check .
uv run --locked --project apps/server pyright --project pyrightconfig.json
uv run --locked --project apps/server pytest apps/server/tests -q
uv run --locked --project apps/server python scripts/check_repository.py
npm --prefix apps/web run format:check
npm --prefix apps/web run lint
npm --prefix apps/web run typecheck
npm --prefix apps/web run test:unit
npm --prefix apps/web run test:coverage
npm --prefix apps/web run build
npm --prefix apps/web run bundle:check
```

For browser integration, build the frontend, install Chromium and run the suite
from `apps/web/`. The real test API uses port 8001 and the preview uses port 4174.

```powershell
Set-Location apps/web
npx playwright install chromium
npm run test:e2e
```

On Linux, `npx playwright install --with-deps chromium` also installs the
required browser system dependencies. The HTML report is available through
`npx playwright show-report`.

To apply supported formatting locally, use `npm --prefix apps/web run format`.
Use `npm --prefix apps/web run lint:fix` for ESLint's available safe fixes, and
review the resulting diff. Python formatting uses
`uv run --locked --project apps/server ruff format .`.

`test:unit` keeps its existing name; `test:coverage` runs the same meaningful tests
with the matching V8 coverage provider. Coverage includes all application source,
including the browser bootstrap, and produces text, HTML, and LCOV under the ignored
`apps/web/coverage/` directory. There is no arbitrary percentage gate.

## Choose a test boundary

- For output, statistics, and historical compatibility, start with the Python
  tests beside the affected contract. For example,
  [`test_benchmark_parity.py`](../apps/server/tests/test_benchmark_parity.py)
  exercises decoded-output comparisons and
  [`test_benchmark_exports.py`](../apps/server/tests/test_benchmark_exports.py)
  checks retained evidence and exports. Use saved fixtures to verify reader or
  summary changes without rerunning performance experiments.
- Use the `spawn` marker when the risk involves child startup, interruption, or
  cleanup. [`test_worker_lifetime.py`](../apps/server/tests/test_worker_lifetime.py)
  exercises real controller and child lifecycles. Run the ordinary and spawn
  suites serially on the same account because some tests exercise the shared
  workload lock. Use the [installed-package probe](#workflows) for packaging risks.
- For dashboard contract changes, test the decoder and hook with Vitest and
  React Testing Library. Use Playwright for browser behavior, including focus,
  uploads and navigation. The [test API launcher](../apps/web/scripts/serve-test-api.py)
  owns a temporary workspace and can generate fixtures and inject a real worker
  exit. Playwright uses one worker and starts its own services. Lighthouse uses
  the same launcher with an empty workspace.

## VS Code interpreter

Open the repository root as the workspace. After the backend `uv sync` above,
use **Python: Select Interpreter** to select
`apps/server/.venv/Scripts/python.exe` on Windows or
`apps/server/.venv/bin/python` on Linux and macOS. If that environment lives at
a new path after moving the checkout, enter the current path explicitly.
Confirm the interpreter and package location from the repository root:

```powershell
uv run --locked --project apps/server python -c "import sys, tachyron; print(sys.executable); print(tachyron.__file__)"
```

The selected interpreter should match the executable printed by `uv`. If editor
diagnostics persist, compare them with the configured Pyright command above.
The checked-in `pythonVersion` sets the supported language baseline independently
of the interpreter used for local development.

## Repository text

`scripts/check_repository.py` is a read-only standard-library check. Git selects
tracked and untracked nonempty text, respecting ignore files and binary attributes.
No extension allowlist hides scripts or extensionless text. Symlinks are not followed.
Empty files need no encoding or whitespace validation. Declare genuine binary
fixtures as binary in `.gitattributes`; do not exclude whole fixture directories.

The checker rejects invalid UTF-8, BOMs (including embedded ones), replacement
characters, C1 controls, and reversible UTF-8 decoded through Windows-1252 or Latin-1.
The latter requires an actual byte round trip; isolated accented letters and
international scripts are allowed. Such sequences remain a heuristic: intentionally
discussing corrupted text should use escaped Unicode literals. No automatic repair
occurs, and diagnostics show locations without quoting file contents.

CR/CRLF, missing final newlines, and accidental trailing spaces/tabs also fail.
Exactly two spaces following Markdown content are allowed as intentional hard breaks.
Use backslash hard breaks when avoiding trailing spaces. Editors preserve Markdown
spaces; Prettier normalizes supported Markdown. Intentional malformed fixtures in
tests are generated at runtime, so checked-in source remains valid.

Git discovery errors, timeouts, and read failures fail the check. Tests that
verify Git discovery need their temporary repositories outside the checkout.

## Documentation links

Install [Lychee 0.24.2](https://github.com/lycheeverse/lychee/releases/tag/lychee-v0.24.2)
and place its executable on PATH. From the repository root, these commands work in
PowerShell and POSIX shells; Lychee handles the quoted glob itself:

```powershell
lychee --offline --include-fragments=anchor-only README.md 'docs/**/*.md'
lychee --cache --max-cache-age 1d README.md 'docs/**/*.md'
```

The first command checks local files and anchors without HTTP requests. CI uses
this mode for pull requests. It deliberately has no cache, so a newly broken local
link cannot be hidden by an earlier result.
Pass `CONTRIBUTING.md` and any edited `AGENTS.md` paths as additional inputs
when changing those guides.

The second checks external HTTP links too, with a one-day response cache, two
retries, twenty-second request timeout, and bounded concurrency. The separate
[external link workflow](../.github/workflows/links.yml) runs weekly and manually;
remote outages fail that job and should be triaged. The only URL exclusion covers
the documented loopback development servers on ports 5173 and 8000, which are not
running in documentation jobs. GitHub and documentation domains are not excluded.

## Workflows

The [release qualification plan](release-qualification.md) covers the shared
candidate for installation, notice, vulnerability and SBOM review. Routine
PR checks still exercise ordinary packaging and builds.

The backend test matrix covers regular CPython 3.11, 3.12, 3.13 and 3.14 on
`ubuntu-latest` and `windows-latest`. Each of the eight jobs installs the locked
dev extra, runs the complete backend suite in separate ordinary/spawn steps,
and builds both wheel and source distribution. Lint and typing run once at the
3.11 language baseline; they are not duplicated across all eight jobs.

The backend job timeout covers setup, both test steps, and package checks. It is
20 minutes on Windows and 10 minutes on Ubuntu. When a lane fails, inspect its
job annotations and the elapsed time of each step. A failed test or package
probe needs its own investigation even when other lanes finish faster.

Each distribution is installed into its own temporary environment outside the
checkout, with runtime versions constrained by an export of the unchanged lock.
The [installed-package probe](../apps/server/tests/installed_package_probe.py)
runs with isolated Python and no pytest/dev dependencies. It checks that imports
come from that environment, optional API packages are absent, installed console
entry points process images sequentially and through real spawn workers, and a
labeled tiny benchmark executes 1/2/4/8-worker configurations. Recomputing its
JSON/CSV exports must produce identical bytes. The same environment then installs
that distribution's API extra and checks API imports, health and OpenAPI.
The full backend suite separately covers statistics, SQLite migration/recovery,
API jobs, cancellation, startup faults, cleanup and sanitized failures.

The aggregate gate requires every matrix job to succeed. Tiny workloads exercise
functional compatibility. Free-threaded builds and Python versions beyond 3.14
are outside this matrix.

The [main CI workflow](../.github/workflows/quality.yml) checks backend and frontend
code, repository text, local documentation links and workflow syntax. It also
calls the security workflow.

Install [actionlint 1.7.12](https://github.com/rhysd/actionlint/releases/tag/v1.7.12)
and run:

```powershell
actionlint .github/workflows/quality.yml .github/workflows/links.yml .github/workflows/security.yml .github/workflows/pr-labeler.yml .github/workflows/pr-title.yml
```

CI verifies the downloaded actionlint archive's pinned SHA256 before execution.
actionlint may use ShellCheck when it is available on the runner.

The required `Quality gate` waits for every quality job, including security checks.
It fails if any prerequisite fails, is cancelled, or is skipped. Regression tests
exercise the actual inline gate script and ensure its dependencies include every
other quality job. No branch-protection bypass is used.

A newer CI run on the same PR supersedes the earlier run. Push and manual runs
get separate concurrency groups so a diagnostic dispatch on `main` does not
replace validation of a merged revision. Lighthouse and external link checks run
in separate workflows, so they can be absent without blocking the aggregate gate.

Backend commands reuse the environment installed by `uv sync --locked`. The two
pytest steps report their ten slowest durations. Frontend production builds run
TypeScript checking before bundling. The browser workflows report Chromium system
package installation and browser download as separate steps so setup failures can
be distinguished from test failures.

The reusable `security.yml` scans Python and JavaScript/TypeScript with CodeQL and
checks committed changes with pinned TruffleHog. Secret verification is disabled
to avoid contacting credential providers; suspected secrets still fail the scan.

`pr-labeler.yml` uses `pull_request_target` only for label metadata. It never checks
out or runs pull-request code. The PR title is passed through an environment
variable and expanded as quoted shell data. Use the issue forms and PR template
to supply sanitized evidence and disclose material AI assistance.

The separate `PR Title` check runs for PRs targeting `main`, including title
edits, and uses the same types as the labeler. Use a lowercase type from
`feat`, `fix`, `docs`, `style`, `refactor`, `perf`, `test`, `chore`, `ci`,
or `build`, followed by an optional scope and breaking-change marker, then a
colon, one space, and a short description. For example, use
`fix(launcher): preserve pending receipts` or `feat(api)!: replace legacy routes`.
After merging this workflow, use a subsequent PR to verify that GitHub Actions
reports `PR Title` and that title-only edits produce a failed check for an
invalid title and a successful check for a valid title. Then add `PR Title`
alongside `Quality gate` in the `main` ruleset with GitHub Actions as its source.

## CodeScene policy

Code Health scoring and PR failure conditions have separate configuration files:

- [code-health-rules.json](../.codescene/code-health-rules.json) keeps `Large Method`
  active at weight `0.5` only for `apps/server/tests/**`. Production weights and all
  thresholds retain their defaults, including test-file length and cohesion.
- [custom-quality-gates.json](../.codescene/custom-quality-gates.json) selects which
  findings fail CodeScene's PR check. It does not change scores, suppress findings,
  or exclude production Python, frontend code, tests, or tooling from analysis.

CodeScene applies the first matching rule. The repository policy explicitly
disables all seven PR gates for `apps/server/tests/**`; the subsequent `**/*`
rule specifies individual gates for all other content.
Keep this catch-all so future directories do not silently lose safeguards.

| Gate                           | Backend tests | All other content |
| ------------------------------ | ------------- | ----------------- |
| `hotspot_decline`              | No            | Yes               |
| `critical_health_rules`        | No            | Yes               |
| `codeowners_for_critical_code` | No            | Yes               |
| `new_code_health`              | No            | No                |
| `advisory_health_rules`        | No            | No                |
| `refactoring_goals`            | No            | Yes               |
| `supervise_goals`              | No            | No                |

The backend-test exception affects failure conditions, not analysis or scoring.
Test findings still need review, including critical findings; pytest, lint,
typing, and GitHub's required `Quality gate` remain enforced. Frontend tests and
repository tooling receive the catch-all gate settings. For production,
critical rules, hotspot decline, critical-code reviewer tagging, and explicitly
assigned refactoring goals remain enforced. Perfect new-file scores and advisory
findings do not automatically fail the PR. Advisory findings still require review;
the goal gate applies to assigned refactoring goals, not every advisory suggestion.
This configuration changes failure conditions, not production scoring or analysis.

### Activation and verification

The file takes effect only after CodeScene's project-specific Pull Request
Integration selects and saves **Configuration as code**, and the file is present
on the branch being evaluated. A local, uncommitted file is not active. Publishing
the file alone while a predefined profile is selected does not activate it either.

Make the configuration available in every repository belonging to the project
before switching modes; a missing configuration produces a PR analysis error.
Avoid simultaneous project-level overrides. The PR reads its branch's file, so
existing branches need the policy before their analyses can use it. Do not change
organization-wide settings for this repository's policy.

After activation, request a fresh CodeScene check using its supported re-run
control. Verify the reported profile, gates, scope, and results. Re-running the
separate GitHub Actions workflow does not establish that CodeScene re-evaluated
the PR. Confirm the GitHub required `Quality gate` still passes and all review
threads remain resolved. Do not report the policy as active or passing before
that provider evaluation succeeds.

### Narrow exceptions

An accepted finding requires an explicit review decision and owner approval for a
CodeScene exception. Record the PR, rule, function, reviewed commit, and rationale.
Use the PR-results exception control for the specific finding; keep production
critical-rule enforcement enabled. A resolved GitHub conversation is not an exception.

CodeScene's documented suppression affects that PR and later checks of the same
PR. Re-review it if the affected function changes before merge; automatic expiry
on a code change is not assumed. Other PRs retain critical-rule enforcement. Do
not replace a narrow exception with a file-wide exclusion, global weight change,
or source-level disable directive. Gate configuration alone does not exempt
previously reviewed critical findings or guarantee a green check.

The schema, profile mapping, and exception scope follow the official
[PR integration documentation](https://codescene.io/docs/guides/pr-integration/integrate-into-ci-cd.html).
The [configuration guide](https://community.codescene.com/help/articles/5747235-setting-up-the-pull-request-integration-for-context-aware-quality)
documents project activation and missing-file behavior. CodeScene's project
template is available from its PR Integration configuration page.

## Bundle baseline

Build first, then run `bundle:check`. The standard-library Node script reports raw
and gzip bytes for each `.js` file directly inside Vite's current `dist/assets/`
output, plus totals in stable filename order. Gzip figures are per-file compression,
not measured network transfer or initial-route loading cost. Missing/empty build
output is an error. Size growth is informational: there are no warning or failure
budgets until representative application measurements justify them.

Chart.js loads in a separate chunk when a results view needs it. Rebuild before
taking a bundle measurement.

Use `npm --prefix apps/web run imports:check` to check import conventions.
`imports:preview` lists changes and `imports:fix` writes them. The normalizer
uses the TypeScript resolver and the checked-in alias. Review its diff before
committing changes.

For an optional audit, install Chromium and run `npm run lighthouse` from
`apps/web/` with ports 8001 and 4173 free. It runs five desktop and five mobile
audits against the production build with a fresh, empty API. Scores are advisory.
Malformed or missing reports fail the audit. Use
`npm run lighthouse:report -- lighthouse-reports/RUN-DIRECTORY` from `apps/web/`
to read a saved report. [Lighthouse workflow](../.github/workflows/lighthouse.yml)
