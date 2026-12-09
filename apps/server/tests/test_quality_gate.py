# Copyright (c) 2026 Hans Valerie
"""Exercise the inline checks used to gate pull requests."""

import json
import os
import re
import subprocess
import sys
import textwrap
from pathlib import Path

import pytest


def test_gate_depends_on_every_other_quality_job() -> None:
    """Check gate depends on every other quality job."""
    workflow = Path(__file__).resolve().parents[3] / ".github/workflows/quality.yml"
    jobs = workflow.read_text(encoding="utf-8").split("\njobs:\n", 1)[1]
    job_names = set(re.findall(r"(?m)^  ([\w-]+):$", jobs))
    gate = jobs.split("  quality-gate:", 1)[1]
    needs = gate.split("    needs:\n", 1)[1].split("    runs-on:", 1)[0]
    assert set(re.findall(r"(?m)^      - ([\w-]+)$", needs)) == job_names - {
        "quality-gate"
    }


@pytest.mark.parametrize(
    ("results", "status", "message"),
    [
        (
            {"lint": {"result": "success"}, "tests": {"result": "success"}},
            0,
            b"All required jobs succeeded",
        ),
        (
            {"lint": {"result": "success"}, "tests": {"result": "failure"}},
            1,
            b"tests (failure)",
        ),
        ({"tests": {"result": "cancelled"}}, 1, b"tests (cancelled)"),
        ({"tests": {"result": "skipped"}}, 1, b"tests (skipped)"),
        ({"tests": {}}, 1, b"tests (missing result)"),
        ({}, 1, b"No required job results were reported"),
    ],
)
def test_aggregate_job_enforces_success(
    results: dict[str, dict[str, str]], status: int, message: bytes
) -> None:
    """Check aggregate job enforces success.

    Args:
        results: Results supplied by the current test fixture.
        status: Expected exit code from the gate script.
        message: Expected outcome reported by the gate.
    """
    workflow = Path(__file__).resolve().parents[3] / ".github/workflows/quality.yml"
    gate = workflow.read_text(encoding="utf-8").split("  quality-gate:", 1)[1]
    match = re.search(r"(?ms)^          python3 - <<'PY'\n(.*?)^          PY$", gate)
    assert match is not None
    script = textwrap.dedent(match.group(1))
    result = subprocess.run(  # noqa: S603 -- Trusted checked-in workflow, no shell.
        [sys.executable, "-c", script],
        env={**os.environ, "REQUIRED_JOB_RESULTS": json.dumps(results)},
        capture_output=True,
        check=False,
        timeout=10,
    )
    assert result.returncode == status
    assert message in (result.stdout if status == 0 else result.stderr)


@pytest.mark.parametrize(
    ("title", "status"),
    [
        ("ci: validate pull request titles", 0),
        ("fix(launcher)!: change ownership validation", 0),
        ("build(deps): bump Pillow", 0),
        ("docs: a", 0),
        ("fix: keep $(false) as literal text", 0),
        ("Update the launcher", 1),
        ("Fix: update the launcher", 1),
        ("update: recover startup", 1),
        ("fix(): validate startup", 1),
        ("fix:validate startup", 1),
        ("fix: ", 1),
        ("fix: validate\nstartup", 1),
    ],
)
def test_pull_request_title_check(title: str, status: int) -> None:
    """Run the actual workflow validator against valid and invalid PR titles."""
    workflow = Path(__file__).resolve().parents[3] / ".github/workflows/pr-title.yml"
    definition = workflow.read_text(encoding="utf-8")
    match = re.search(
        r"(?ms)^          python3 - <<'PY'\n(.*?)^          PY$", definition
    )
    assert match is not None
    result = subprocess.run(  # noqa: S603 -- Trusted checked-in workflow, no shell.
        [sys.executable, "-c", textwrap.dedent(match.group(1))],
        env={**os.environ, "PR_TITLE": title},
        capture_output=True,
        check=False,
        timeout=10,
    )
    assert result.returncode == status
    if status:
        assert b"Use a Conventional Commit title" in result.stderr
