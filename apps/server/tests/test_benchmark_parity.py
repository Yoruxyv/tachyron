# Copyright (c) 2026 Hans Valerie
"""Sequential benchmark v3 output coverage, publication and compatibility."""

import json
from dataclasses import replace
from pathlib import Path
from threading import Event
from unittest.mock import Mock

import pytest
from PIL import Image

from tachyron.api import create_app
from tachyron.benchmarking import runner
from tachyron.benchmarking.exports import read_experiment
from tachyron.benchmarking.models import (
    BenchmarkError,
    OutputParity,
    ParityBenchmarkConfig,
    RunRecord,
)
from tachyron.benchmarking.stats import summarize
from tachyron.jobs.coordinator import Settings
from tachyron.jobs.models import Metrics
from tachyron.processing import (
    BatchResult,
    DatasetManifest,
    TransformConfig,
    run_sequential,
)
from tests.benchmark_helpers import example_experiment, make_manifest
from tests.job_helpers import BODY, local_client, terminal

TINY = ParityBenchmarkConfig(
    worker_counts=(1,), repetitions=1, tiny=True, include_sequential=True
)


@pytest.mark.spawn
def test_sequential_reference_verifies_real_spawn_and_survives_roundtrip(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Check sequential reference verifies real spawn and survives roundtrip.

    Args:
        tmp_path: Pytest-managed temporary workspace for the case.
        monkeypatch: Scoped fixture that restores changes after the test.
    """
    inline = Mock(wraps=runner.run_sequential)
    monkeypatch.setattr(runner, "run_sequential", inline)
    result = runner.run_experiment(
        make_manifest(tmp_path / "input"), tmp_path / "run", TransformConfig(3, 2), TINY
    )
    assert inline.call_count == 2
    assert result.plan[0].workers == 0
    assert result.plan[0].warmup
    assert result.status == "success"
    checks = [record.parity for record in result.records]
    assert len(checks) == 4
    assert all(
        check is not None and check.verified == 3 and not check.issues
        for check in checks
    )
    assert len({check.pixels_sha256 for check in checks if check is not None}) == 1
    assert not tuple((tmp_path / "run/batches").rglob("*.png"))
    serial, single = summarize(result)
    assert serial.workers == 0
    assert serial.speedup == 1
    assert serial.efficiency_percent is None
    assert single.workers == 1
    assert serial.elapsed is not None
    assert single.elapsed is not None
    assert serial.elapsed.mean is not None
    assert single.elapsed.mean is not None
    assert single.speedup == pytest.approx(serial.elapsed.mean / single.elapsed.mean)
    raw = tmp_path / "run/runs.json"
    assert read_experiment(raw) == result
    persisted = Metrics.from_experiment(result)
    assert Metrics.model_validate_json(persisted.model_dump_json()) == persisted
    data = json.loads(raw.read_text(encoding="utf-8"))
    data["records"][1]["parity"]["pixels_sha256"] = "b" * 64
    forged = tmp_path / "forged.json"
    forged.write_text(json.dumps(data), encoding="utf-8")
    with pytest.raises(BenchmarkError, match="Invalid benchmark export"):
        read_experiment(forged)


def test_verification_does_not_extend_processing_duration(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Check verification does not extend processing duration.

    Args:
        tmp_path: Pytest-managed temporary workspace for the case.
        monkeypatch: Scoped fixture that restores changes after the test.
    """
    clock = 0.0
    verify = runner.verify_outputs

    def timer() -> float:
        """Provide timer behavior for the test."""
        nonlocal clock
        clock += 1
        return clock

    def delayed_verify(
        manifest: DatasetManifest,
        batch: BatchResult,
        config: TransformConfig,
        reference: tuple[str | None, ...] | None,
    ) -> tuple[OutputParity, tuple[str | None, ...]]:
        """Provide delayed verify behavior for the test.

        Args:
            manifest: Frozen ordered input entries and their resource limits.
            batch: Completed processing batch and its image accounting.
            config: Fixed image transformation and dimensions.
            reference: Decoded sequential digests indexed by manifest position.
        """
        nonlocal clock
        clock += 10
        return verify(manifest, batch, config, reference)

    monkeypatch.setattr(runner, "perf_counter", timer)
    monkeypatch.setattr(runner, "verify_outputs", delayed_verify)
    monkeypatch.setattr(runner, "run_parallel", Mock(side_effect=_pool))
    result = runner.run_experiment(
        make_manifest(tmp_path / "input"), tmp_path / "run", TransformConfig(2, 2), TINY
    )
    assert [record.elapsed_seconds for record in result.records] == [1.0] * 4
    assert clock == 48


def _pool(
    manifest: DatasetManifest,
    directory: Path,
    transform: TransformConfig,
    workers: int,
    *,
    custom_comparison: bool,
) -> BatchResult:
    """Provide pool behavior for the test.

    Args:
        manifest: Frozen ordered input entries and their resource limits.
        directory: Run or receipt directory associated with this operation.
        transform: Shared output dimensions and PNG transformation.
        workers: Requested process count.
        custom_comparison: Whether to exercise the custom comparison case.

    Returns:
        Batch outcomes and the owned output location.
    """
    assert workers == 1
    assert custom_comparison
    return run_sequential(manifest, directory, transform)


@pytest.mark.parametrize(
    ("damage", "expected"),
    [
        ("pixels", "pixel_mismatch"),
        ("dimensions", "invalid_output"),
        ("mode", "invalid_output"),
        ("missing_file", "missing_output"),
        ("missing_result", "missing_result"),
        ("extra", None),
    ],
)
def test_output_damage_fails_and_retains_report(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, damage: str, expected: str | None
) -> None:
    """Check output damage fails and retains report.

    Args:
        tmp_path: Pytest-managed temporary workspace for the case.
        monkeypatch: Scoped fixture that restores changes after the test.
        damage: Damage supplied by the current test fixture.
        expected: Expected identity or comparison value for validation.
    """

    def broken(
        manifest: DatasetManifest,
        directory: Path,
        transform: TransformConfig,
        workers: int,
        *,
        custom_comparison: bool,
    ) -> BatchResult:
        """Provide broken behavior for the test.

        Args:
            manifest: Frozen ordered input entries and their resource limits.
            directory: Run or receipt directory associated with this operation.
            transform: Shared output dimensions and PNG transformation.
            workers: Requested process count.
            custom_comparison: Whether to exercise the custom comparison case.

        Returns:
            Batch outcomes and the owned output location.
        """
        batch = _pool(
            manifest, directory, transform, workers, custom_comparison=custom_comparison
        )
        name = batch.outcomes[0].output_name
        assert name is not None
        output = directory / name
        if damage == "missing_file":
            output.unlink()
        elif damage == "missing_result":
            output.unlink()
            return replace(batch, outcomes=batch.outcomes[1:])
        else:
            target = directory / "extra.png" if damage == "extra" else output
            size = (1, 1) if damage == "dimensions" else (2, 2)
            with Image.new("RGB" if damage == "mode" else "L", size) as image:
                image.save(target)
        return batch

    monkeypatch.setattr(runner, "run_parallel", broken)
    directory = tmp_path / "run"
    result = runner.run_experiment(
        make_manifest(tmp_path / "input"), directory, TransformConfig(2, 2), TINY
    )
    assert result.status == "failed"
    assert len(result.records) == 2
    failure = result.records[-1]
    assert failure.error_code == "output_verification_failure"
    parity = failure.parity
    assert parity is not None
    assert parity.pixels_sha256 is None
    assert parity.verified == (3 if damage == "extra" else 2)
    assert parity.unexpected_output == (damage == "extra")
    assert [(issue.index, issue.code) for issue in parity.issues] == (
        [] if expected is None else [(0, expected)]
    )
    assert tuple((directory / "batches" / failure.step.run_id).glob("*.png"))
    assert read_experiment(directory / "runs.json") == result
    assert all(row.speedup is None for row in summarize(result, require_complete=False))


def test_failed_reference_keeps_partial_image_coverage(tmp_path: Path) -> None:
    """Check failed reference keeps partial image coverage.

    Args:
        tmp_path: Pytest-managed temporary workspace for the case.
    """
    result = runner.run_experiment(
        make_manifest(tmp_path / "input", corrupt=True),
        tmp_path / "run",
        TransformConfig(2, 2),
        TINY,
    )
    assert result.status == "failed"
    (record,) = result.records
    assert record.step.workers == 0
    assert record.error_code == "image_failure"
    assert record.parity is not None
    assert record.parity.verified == 3
    assert [(issue.index, issue.code) for issue in record.parity.issues] == [
        (3, "image_failure")
    ]
    assert read_experiment(tmp_path / "run/runs.json") == result


def test_cancel_after_reference_does_not_start_a_worker(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Check cancel after reference does not start a worker.

    Args:
        tmp_path: Pytest-managed temporary workspace for the case.
        monkeypatch: Scoped fixture that restores changes after the test.
    """
    stop = Event()
    pool = Mock(side_effect=AssertionError("no worker pool should start"))
    monkeypatch.setattr(runner, "run_parallel", pool)

    def cancel(record: RunRecord) -> None:
        """Coordinate the cancel step in the test.

        Args:
            record: Benchmark record associated with the planned step.
        """
        assert record.step.workers == 0
        assert record.parity is not None
        stop.set()

    result = runner.run_experiment(
        make_manifest(tmp_path / "input"),
        tmp_path / "run",
        TransformConfig(2, 2),
        TINY,
        cancelled=stop.is_set,
        on_record=cancel,
    )
    assert result.status == "interrupted"
    assert len(result.records) == 1
    pool.assert_not_called()
    assert read_experiment(tmp_path / "run/runs.json") == result


def test_v3_api_persists_request_reference_and_baseline(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Check v3 API persists request reference and baseline.

    Args:
        tmp_path: Pytest-managed temporary workspace for the case.
        monkeypatch: Scoped fixture that restores changes after the test.
    """
    monkeypatch.setattr(runner, "run_parallel", Mock(side_effect=_pool))
    manifest = make_manifest(tmp_path / "input")
    settings = Settings({"tiny": manifest.root}, tmp_path / "history")
    payload: dict[str, object] = {
        **BODY,
        "worker_counts": [1],
        "include_sequential": True,
    }
    with local_client(create_app(settings)) as client:
        accepted = client.post("/api/jobs", json=payload)
        assert accepted.status_code == 202, accepted.text
        assert accepted.json()["total_batches"] == 4
        job = terminal(client, accepted.json()["id"])
        assert job.state == "COMPLETED"
        metrics = client.get(f"/api/jobs/{job.id}/metrics").json()
        assert metrics["schema_version"] == 3
        assert metrics["speedup_baseline"] == "sequential"
        assert metrics["experiment"]["config"]["include_sequential"] is True
        assert metrics["experiment"]["records"][0]["parity"]["verified"] == 3
    with local_client(create_app(settings)) as client:
        detail = client.get(f"/api/benchmarks/{job.id}").json()
        assert detail["job"]["request"]["include_sequential"] is True
        assert detail["result"] == metrics


def test_v3_api_retains_output_verification_failure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Check v3 API retains output verification failure.

    Args:
        tmp_path: Pytest-managed temporary workspace for the case.
        monkeypatch: Scoped fixture that restores changes after the test.
    """

    def pool_without_output(
        manifest: DatasetManifest,
        directory: Path,
        transform: TransformConfig,
        workers: int,
        *,
        custom_comparison: bool,
    ) -> BatchResult:
        """Provide pool without output behavior for the test.

        Args:
            manifest: Frozen ordered input entries and their resource limits.
            directory: Run or receipt directory associated with this operation.
            transform: Shared output dimensions and PNG transformation.
            workers: Requested process count.
            custom_comparison: Whether to exercise the custom comparison case.

        Returns:
            Batch outcomes and the owned output location.
        """
        batch = _pool(
            manifest, directory, transform, workers, custom_comparison=custom_comparison
        )
        name = batch.outcomes[0].output_name
        assert name is not None
        (directory / name).unlink()
        return batch

    monkeypatch.setattr(runner, "run_parallel", pool_without_output)
    manifest = make_manifest(tmp_path / "input")
    settings = Settings({"tiny": manifest.root}, tmp_path / "history")
    with local_client(create_app(settings)) as client:
        accepted = client.post(
            "/api/jobs",
            json={**BODY, "worker_counts": [1], "include_sequential": True},
        )
        assert accepted.status_code == 202, accepted.text
        job = terminal(client, accepted.json()["id"])
        assert job.state == "FAILED"
        assert job.error_code == "output_verification_failure"
        assert (job.completed_batches, job.succeeded_images, job.failed_images) == (
            2,
            6,
            0,
        )
        assert client.get(f"/api/jobs/{job.id}/metrics").status_code == 409
        result = client.get(f"/api/benchmarks/{job.id}").json()["result"]
    failed = result["experiment"]["records"][-1]
    assert failed["parity"]["verified"] == 2
    assert failed["parity"]["issues"] == [{"index": 0, "code": "missing_output"}]
    assert all(row["speedup"] is None for row in result["summaries"])


def test_old_metrics_wire_shape_excludes_v3_fields() -> None:
    """Check old metrics wire shape excludes v3 fields."""
    metrics = Metrics.from_experiment(example_experiment())
    payload = json.loads(metrics.model_dump_json())
    assert "speedup_baseline" not in payload
    assert all("parity" not in record for record in payload["experiment"]["records"])
    assert Metrics.model_validate_json(json.dumps(payload)) == metrics
    assert "experiment" not in metrics.model_dump(exclude={"experiment"})
    assert (
        "records"
        not in metrics.model_dump(exclude={"experiment": {"records"}})["experiment"]
    )
