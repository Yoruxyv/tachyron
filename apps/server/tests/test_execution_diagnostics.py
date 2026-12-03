# Copyright (c) 2026 Hans Valerie
"""Opt-in shareable export, historical receipts and privacy boundaries."""

import json
from pathlib import Path

import pytest

from tachyron.execution import run_local
from tachyron.execution.cli import main
from tachyron.processing import TransformConfig


@pytest.mark.spawn
def test_cli_diagnoses_legacy_receipt_and_exclusively_writes_json(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """Check CLI diagnoses legacy receipt and exclusively writes JSON.

    Args:
        tmp_path: Pytest-managed temporary workspace for the case.
        capsys: Pytest capture fixture for stdout and stderr verification.
    """
    dataset = tmp_path / "private-dataset"
    dataset.mkdir()
    (dataset / "api-key-secret.png").write_bytes(b"not an image")
    run = tmp_path / "private-run"
    result = run_local(dataset, run, TransformConfig(2, 2), 1)
    export = tmp_path / "share.json"
    assert main(["diagnose", str(run), "--output", str(export)]) == 0
    assert capsys.readouterr() == ("", "")
    content = export.read_text(encoding="utf-8")
    summary = json.loads(content)
    assert summary["schema_version"] == 1
    assert summary["mode"] == "worker-failure-diagnostics-v1"
    assert summary["source"] == "local_receipt"
    assert summary["state"] == "FAILED"
    assert summary["image_error_codes"] == {"invalid_image": 1}
    assert summary["telemetry"]["status"] == "missing"
    assert summary["telemetry"]["transport_dropped_lower_bound"] is None
    assert summary["work"] == {
        "acknowledged": 1,
        "succeeded": 0,
        "failed": 1,
        "unknown": 0,
        "not_started": 0,
        "pending": 0,
    }
    assert all(
        private not in content
        for private in (
            json.dumps(str(tmp_path))[1:-1],
            dataset.name,
            "api-key-secret",
            result.execution_id,
            result.manifest_sha256,
        )
    )
    assert main(["diagnose", str(run), "--output", str(export)]) == 2
    assert capsys.readouterr().err == "error: could not write a new diagnostics file\n"
    assert export.read_text(encoding="utf-8") == content
    assert not list(tmp_path.glob(".tachyron-*.tmp"))
    assert main(["diagnose", str(run), "--output", str(run / "telemetry.json")]) == 2
    assert not (run / "telemetry.json").exists()
    assert "could not write" in capsys.readouterr().err

    (run / "telemetry.json").write_text('{"secret": "keep-private"}', encoding="utf-8")
    assert main(["diagnose", str(run)]) == 0
    invalid = capsys.readouterr().out
    assert "keep-private" not in invalid
    invalid_summary = json.loads(invalid)
    assert invalid_summary["telemetry"]["status"] == "invalid"
    assert invalid_summary["work"] == summary["work"]

    (run / "execution.json").write_text('{"secret": "keep-private"', encoding="utf-8")
    new_export = tmp_path / "new-share.json"
    assert main(["diagnose", str(run), "--output", str(new_export)]) == 2
    assert not new_export.exists()
    assert capsys.readouterr() == (
        "",
        "error: execution receipts are invalid or unavailable\n",
    )
