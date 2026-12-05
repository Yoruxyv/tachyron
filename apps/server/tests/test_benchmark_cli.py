# Copyright (c) 2026 Hans Valerie
"""Benchmark CLI validation, sanitization and guarded real-process execution."""

import json
import subprocess
import sys
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import psutil
import pytest

from tachyron import benchmark_cli
from tachyron.benchmarking import runner
from tachyron.benchmarking.exports import publish_exports
from tachyron.execution import resources
from tests.benchmark_helpers import example_experiment, make_manifest


def test_compare_cli_recomputes_from_raw_evidence_and_rejects_failed_input(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """Check compare CLI recomputes from raw evidence and rejects failed input.

    Args:
        tmp_path: Pytest-managed temporary workspace for the case.
        capsys: Pytest capture fixture for stdout and stderr verification.
    """
    source = tmp_path / "source"
    source.mkdir()
    publish_exports(example_experiment(), source)
    assert (
        benchmark_cli.main(
            [
                "compare",
                str(source / "runs.json"),
                "--output",
                str(tmp_path / "comparison"),
            ]
        )
        == 0
    )
    response = json.loads(capsys.readouterr().out)
    assert response["status"] == "success"
    assert response["summaries"][0]["speedup"] == pytest.approx(1)
    failed = replace(example_experiment(), records=(), status="failed")
    failure_dir = tmp_path / "failed"
    failure_dir.mkdir()
    publish_exports(failed, failure_dir)
    assert (
        benchmark_cli.main(
            [
                "compare",
                str(failure_dir / "runs.json"),
                "--output",
                str(tmp_path / "invalid"),
            ]
        )
        == 2
    )
    assert not (tmp_path / "invalid").exists()


def test_benchmark_cli_validates_before_discovery_and_sanitizes_errors(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """Check benchmark CLI validates before discovery and sanitizes errors.

    Args:
        tmp_path: Pytest-managed temporary workspace for the case.
        capsys: Pytest capture fixture for stdout and stderr verification.
    """
    assert (
        benchmark_cli.main(
            [
                "run",
                str(tmp_path / "missing"),
                "--output",
                str(tmp_path / "experiment"),
                "--repetitions",
                "1",
            ]
        )
        == 2
    )
    output = capsys.readouterr()
    assert not output.out
    assert str(tmp_path) not in output.err
    assert not (tmp_path / "experiment").exists()


def test_benchmark_cli_reports_capacity_refusal_before_opening_output(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """Check benchmark CLI reports capacity refusal before opening output.

    Args:
        tmp_path: Pytest-managed temporary workspace for the case.
        monkeypatch: Scoped fixture that restores changes after the test.
        capsys: Pytest capture fixture for stdout and stderr verification.
    """
    manifest = make_manifest(tmp_path / "input")
    output = tmp_path / "experiment"
    monkeypatch.setattr(
        resources,
        "observe_resources",
        Mock(return_value=SimpleNamespace(candidates=(1,))),
    )
    pool = Mock(
        side_effect=AssertionError("capacity refusal must precede pool startup")
    )
    monkeypatch.setattr(runner, "run_parallel", pool)

    assert (
        benchmark_cli.main(
            [
                "run",
                str(manifest.root),
                "--output",
                str(output),
                "--tiny",
                "--worker-counts",
                "1",
                "2",
                "--include-sequential",
            ]
        )
        == 2
    )
    captured = capsys.readouterr()
    assert captured.out == ""
    assert (
        captured.err
        == "error: worker_capacity_unavailable: requested comparison exceeds observed host capacity\n"
    )
    assert not output.exists()
    pool.assert_not_called()


@pytest.mark.spawn
def test_guarded_benchmark_cli_real_run_and_compare_without_http(
    tmp_path: Path,
) -> None:
    """Check guarded benchmark CLI real run and compare without HTTP.

    Args:
        tmp_path: Pytest-managed temporary workspace for the case.
    """
    dataset = tmp_path / "input"
    make_manifest(dataset)
    command = [sys.executable, "-I", "-m", "tachyron.benchmark_cli"]
    run = subprocess.run(  # noqa: S603 -- Fixed installed module with generated paths, no shell.
        [
            *command,
            "run",
            str(dataset),
            "--output",
            str(tmp_path / "experiment"),
            "--tiny",
            "--width",
            "2",
            "--height",
            "2",
        ],
        capture_output=True,
        text=True,
        check=False,
        timeout=90,
    )
    assert run.returncode == 0, run.stderr
    response = json.loads(run.stdout)
    assert response["status"] == "success"
    assert response["tiny"] is True
    assert len(response["summaries"]) == 4
    compared = subprocess.run(  # noqa: S603 -- Same trusted module and owned input/output paths.
        [
            *command,
            "compare",
            str(tmp_path / "experiment/runs.json"),
            "--output",
            str(tmp_path / "comparison"),
        ],
        capture_output=True,
        text=True,
        check=False,
        timeout=15,
    )
    assert compared.returncode == 0, compared.stderr
    assert json.loads(compared.stdout)["summaries"] == response["summaries"]


@pytest.mark.parametrize(
    "failure",
    [
        psutil.AccessDenied(123, name="private process detail"),
        OSError("private process detail"),
    ],
)
def test_benchmark_cli_sanitizes_unrelated_failures(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    failure: Exception,
) -> None:
    """Check benchmark CLI sanitizes unrelated failures.

    Args:
        tmp_path: Pytest-managed temporary workspace for the case.
        monkeypatch: Scoped fixture that restores changes after the test.
        capsys: Pytest capture fixture for stdout and stderr verification.
        failure: Failure retained from the owned operation or supplied by the
            caller.
    """
    manifest = make_manifest(tmp_path / "input")
    monkeypatch.setattr(
        benchmark_cli,
        "run_experiment",
        Mock(side_effect=failure),
    )
    assert (
        benchmark_cli.main(
            [
                "run",
                str(manifest.root),
                "--output",
                str(tmp_path / "experiment"),
                "--tiny",
            ]
        )
        == 2
    )
    captured = capsys.readouterr()
    assert not captured.out
    assert "benchmark setup, execution, comparison or export failed" in captured.err
    assert "private process detail" not in captured.err
    assert str(tmp_path) not in captured.err
