# Copyright (c) 2026 Hans Valerie
"""Verify Gaussian Blur pixels and the fixed filters' execution contracts."""

import csv
import hashlib
import json
import subprocess
import sys
from dataclasses import asdict, replace
from pathlib import Path
from time import monotonic, sleep
from typing import cast
from unittest.mock import Mock

import pytest
from PIL import Image

from tachyron.api import create_app
from tachyron.benchmarking.exports import read_experiment
from tachyron.benchmarking.models import (
    BenchmarkCapacityError,
    BenchmarkConfig,
    CustomBenchmarkConfig,
)
from tachyron.benchmarking.runner import run_experiment
from tachyron.execution import inspect_execution, resources, run_local
from tachyron.jobs.coordinator import Coordinator, Settings
from tachyron.processing import (
    EdgeDetectionTransformConfig,
    GaussianBlurTransformConfig,
    ProcessingError,
    ResourceLimits,
    RgbTransformConfig,
    TransformConfig,
    build_manifest,
    run_sequential,
    transform_config,
)
from tests.benchmark_helpers import example_experiment, make_manifest
from tests.job_helpers import BODY, local_client, terminal

BLUR = "resize-gaussian-blur-v1"
IMPULSES = (
    "ff0032000032000032000032000032"
    "00003200003200ff32000032000032"
    "000032000032000032000032000032"
)
# Calculated from clamped separable five-tap box passes using Pillow 13.0.0's
# 24-bit weights (1677722, 4473924, 4473924, 4473924, 1677722). Round each
# of three horizontal and three vertical passes. No fixture calls GaussianBlur.
EXPECTED_IMPULSES = (
    "310c32260d32180e320c0d32050c32"
    "290c32200d32140e320a0d32040c32"
    "200c321a0d32100e32080d32030c32"
)
EDGE = "00000000ffffffffff"
EXPECTED_EDGE = "0b0b0b1c1c1c3b3b3b676767989898c4c4c4e3e3e3f5f5f5fdfdfd"
# Luma of the same RGB impulse fixture followed by clipped integer 3x3 Laplacian.
FILTER_CASES = [
    pytest.param(GaussianBlurTransformConfig, "RGB", EXPECTED_IMPULSES, id="blur"),
    pytest.param(
        EdgeDetectionTransformConfig, "L", "52060606060600ff00060606060606", id="edge"
    ),
]


def _save_pixels(path: Path, mode: str, size: tuple[int, int], pixels: str) -> None:
    """Write an exact input PNG, with index zero transparent for the palette case.

    Args:
        path: New test image path.
        mode: Input pixel mode.
        size: Input dimensions.
        pixels: Hexadecimal input bytes in row-major order.
    """
    with Image.frombytes(mode, size, bytes.fromhex(pixels)) as image:
        if mode == "P":
            image.putpalette(bytes((90, 20, 200, 9, 130, 50)))
            image.info["transparency"] = 0
        image.save(path)


def _check_png(
    path: Path, size: tuple[int, int], expected: str, mode: str = "RGB"
) -> None:
    """Decode the actual file and compare every normalized sample.

    Args:
        path: Published PNG path.
        size: Expected output size.
        expected: Hexadecimal reference pixels independent of the processor.
        mode: Expected decoded mode.
    """
    with Image.open(path) as image:
        assert (image.format, image.mode, image.size) == ("PNG", mode, size)
        assert getattr(image, "n_frames", 1) == 1
        assert image.tobytes() == bytes.fromhex(expected)
        assert not image.info


@pytest.mark.parametrize(
    ("mode", "input_size", "size", "pixels", "expected"),
    [
        pytest.param("RGB", (1, 1), (4, 3), "176fcd", "176fcd" * 12, id="constant"),
        pytest.param("RGB", (5, 3), (5, 3), IMPULSES, EXPECTED_IMPULSES, id="impulses"),
        pytest.param("L", (9, 1), (9, 1), EDGE, EXPECTED_EDGE, id="sharp-edge-row"),
        pytest.param("L", (1, 9), (1, 9), EDGE, EXPECTED_EDGE, id="sharp-edge-column"),
        pytest.param(
            "RGB",
            (3, 4),
            (7, 5),
            "0450d2dc2805" * 6,
            "654085693f7f6e3e77703e746e3e77693f7f654085"
            "6c3e7e6f3e79703d74723d72703d746f3e796c3e7e"
            "773c74763c72743c70743c70743c70763c72773c74"
            "813a697d3a6b783b6d763b6e783b6d7d3a6b813a69"
            "8838628239667b3a6a783a6c7b3a6a823966883862",
            id="checker-after-resize",
        ),
        pytest.param(
            "RGBA",
            (3, 2),
            (3, 2),
            "5a14c8009d0d418000ff00ff1482c8ffffffff008cbe0e80",
            "97cfaf94d2a291d69696ceaf94d2a491d598",
            id="white-composite-before-filter",
        ),
        pytest.param(
            "P",
            (2, 2),
            (2, 2),
            "00010001",
            "86c29a82bf9786c29a82bf97",
            id="transparent-palette",
        ),
    ],
)
def test_gaussian_blur_matches_independent_pixels(
    tmp_path: Path,
    mode: str,
    input_size: tuple[int, int],
    size: tuple[int, int],
    pixels: str,
    expected: str,
) -> None:
    """Check exact, independently derived PNG samples including singleton axes.

    Args:
        tmp_path: Test-owned input and output roots.
        mode: Source color mode.
        input_size: Source pixel dimensions.
        size: Requested output dimensions.
        pixels: Independent fixture bytes.
        expected: Exact reference output from the locked blur semantics.
    """
    source = tmp_path / "input"
    source.mkdir()
    _save_pixels(source / "source.png", mode, input_size, pixels)
    result = run_sequential(
        build_manifest(source), tmp_path / "output", transform_config(BLUR, *size)
    )
    assert (result.succeeded, result.failed) == (1, 0)
    outcome = result.outcomes[0]
    assert outcome.output_name is not None
    assert outcome.input_size == input_size
    _check_png(result.output_dir / outcome.output_name, size, expected)
    assert result.to_dict()["pipeline"] == BLUR


@pytest.mark.parametrize(
    "transform_type", [GaussianBlurTransformConfig, EdgeDetectionTransformConfig]
)
def test_fixed_filter_respects_pixel_cap_and_allocation_failure(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    transform_type: type[TransformConfig],
) -> None:
    """Reject excess dimensions before output and report filter allocation failure.

    Args:
        tmp_path: Test-owned input and output roots.
        monkeypatch: Scope the injected Pillow allocation failure.
        transform_type: Fixed pipeline to exercise.
    """
    source = tmp_path / "input"
    source.mkdir()
    _save_pixels(source / "source.png", "RGB", (5, 3), IMPULSES)
    config = transform_type(5, 3)
    output = tmp_path / "output"
    with pytest.raises(ProcessingError, match="pixel limit") as refused:
        run_sequential(
            build_manifest(source, ResourceLimits(max_output_pixels=14)), output, config
        )
    assert refused.value.code == "resource_limit"
    assert not output.exists()
    monkeypatch.setattr(Image.Image, "filter", Mock(side_effect=MemoryError))
    result = run_sequential(build_manifest(source), output, config)
    assert (result.succeeded, result.failed) == (0, 1)
    assert result.outcomes[0].error_code == "resource_limit"
    assert not tuple(output.glob("*.png"))


@pytest.mark.parametrize(
    ("base_type", "filter_type", "extra_bytes", "budget_mib"),
    [
        pytest.param(
            RgbTransformConfig,
            GaussianBlurTransformConfig,
            128 * 1024**2 + 16 * 1024,
            800,
            id="blur",
        ),
        pytest.param(
            TransformConfig, EdgeDetectionTransformConfig, 16 * 1024**2, 650, id="edge"
        ),
    ],
)
def test_fixed_filter_workspace_changes_pool_admission(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    base_type: type[TransformConfig],
    filter_type: type[TransformConfig],
    extra_bytes: int,
    budget_mib: int,
) -> None:
    """Exercise both benchmark schedules and Manual under controlled headroom.

    Args:
        tmp_path: Test-owned input and output roots.
        monkeypatch: Scope the synthetic host capacity snapshot.
        base_type: Unfiltered transform with the same output mode.
        filter_type: Fixed filter whose workspace must be admitted.
        extra_bytes: Expected additional worker bytes at the tested dimensions.
        budget_mib: Host admission budget in the controlled scenario.
    """
    environment = replace(
        example_experiment().context.environment,
        logical_cpus=8,
        cpu_affinity=tuple(range(8)),
        available_memory_mib=2 * budget_mib,
    )
    monkeypatch.setattr(
        resources, "capture_environment", Mock(return_value=environment)
    )
    monkeypatch.setattr(resources, "sys", Mock(platform="win32"))
    manifest = make_manifest(tmp_path / "input")
    base = base_type(4096, 4096)
    config = filter_type(4096, 4096)
    assert config != base
    assert asdict(config) == asdict(base)
    assert config.max_output_bytes() == base.max_output_bytes()
    assert config.extra_working_bytes == extra_bytes
    assert base.extra_working_bytes == 0
    counts = (1, 2)
    compressed_bytes = max(entry.size_bytes for entry in manifest.entries)
    raw_capacity = resources.observe_resources(
        base, 12, compressed_bytes, worker_counts=counts
    )
    filtered_capacity = resources.observe_resources(
        config, 12, compressed_bytes, worker_counts=counts
    )
    assert (
        raw_capacity.memory_budget_mib
        == filtered_capacity.memory_budget_mib
        == budget_mib
    )
    assert raw_capacity.candidates == (1, 2)
    assert filtered_capacity.candidates == (1,)
    assert (
        filtered_capacity.estimated_worker_mib - raw_capacity.estimated_worker_mib
        == (extra_bytes / 1024**2)
    )

    for schedule in (
        BenchmarkConfig(tiny=True, repetitions=1),
        CustomBenchmarkConfig(tiny=True, repetitions=1, worker_counts=(2,)),
    ):
        with pytest.raises(BenchmarkCapacityError, match="host capacity"):
            run_experiment(manifest, tmp_path / "benchmark", config, schedule)
    with pytest.raises(ProcessingError, match="host capacity") as refused:
        run_local(manifest.root, tmp_path / "manual", config, 2)
    assert refused.value.code == "resource_limit"
    assert not (tmp_path / "benchmark").exists()
    assert not (tmp_path / "manual").exists()


@pytest.mark.spawn
@pytest.mark.parametrize(("transform_type", "mode", "expected"), FILTER_CASES)
def test_fixed_filter_benchmark_and_manual_preserve_real_spawn_outputs_and_identity(
    tmp_path: Path,
    transform_type: type[TransformConfig],
    mode: str,
    expected: str,
) -> None:
    """Keep exact parity, exported identity, and the Manual receipt through API paths.

    Args:
        tmp_path: Test-owned input, history, and output roots.
        transform_type: Fixed pipeline to admit.
        mode: Independently specified output mode.
        expected: Exact decoded output for the input fixture.
    """
    source = tmp_path / "input"
    source.mkdir()
    _save_pixels(source / "source.png", "RGB", (5, 3), IMPULSES)
    settings = Settings({"tiny": source}, tmp_path / "history")
    operation = transform_type.pipeline
    body: dict[str, object] = {**BODY, "operation": operation, "width": 5, "height": 3}
    with local_client(create_app(settings)) as client:
        response = client.post(
            "/api/jobs", json={**body, "worker_counts": [1], "include_sequential": True}
        )
        assert response.status_code == 202, response.text
        job = terminal(client, response.json()["id"])
        assert job.state == "COMPLETED"
        assert job.request.operation == operation
        coordinator = cast("Coordinator", client.app_state["coordinator"])
        directory = coordinator.directory / job.id / "experiment"
        _check_benchmark_exports(directory, transform_type(5, 3), expected)
        detail = client.get(f"/api/benchmarks/{job.id}").json()
        assert detail["result"]["experiment"]["context"]["pipeline"] == operation
        assert (
            client.post(
                "/api/operations",
                json={"dataset_id": "tiny", "mode": "adaptive", "operation": operation},
            ).status_code
            == 422
        )
        assert (
            client.post(
                "/api/operations",
                json={
                    "dataset_id": "tiny",
                    "mode": "reuse",
                    "calibration_id": "00000000-0000-4000-8000-000000000001",
                    "operation": operation,
                },
            ).status_code
            == 422
        )
        accepted = client.post(
            "/api/operations",
            json={
                "dataset_id": "tiny",
                "mode": "manual",
                "width": 5,
                "height": 3,
                "workers": 1,
                "operation": operation,
            },
        )
        assert accepted.status_code == 202, accepted.text
        snapshot = accepted.json()
        run_id = snapshot["run_id"]
        assert snapshot["operation"] == operation
        deadline = monotonic() + 20
        while snapshot["state"] in ("QUEUED", "RUNNING") and monotonic() < deadline:
            sleep(0.02)
            snapshot = client.get(f"/api/operations/{run_id}").json()
        assert snapshot["state"] == "COMPLETED", snapshot
        assert snapshot["operation"] == operation
        _check_manual_receipts(
            coordinator.directory / "operations" / run_id, operation, mode, expected
        )
    with local_client(create_app(settings)) as restarted:
        assert (
            restarted.get("/api/benchmarks").json()[0]["job"]["request"]["operation"]
            == operation
        )
        assert restarted.get(f"/api/benchmarks/{job.id}").json() == detail


def _check_benchmark_exports(
    directory: Path, config: TransformConfig, expected: str
) -> None:
    """Read the retained JSON and CSV and compare the decoded reference digest.

    Args:
        directory: Completed benchmark evidence directory.
        config: Expected transform restored from persisted evidence.
        expected: Exact decoded output for the input fixture.
    """
    result = read_experiment(directory / "runs.json")
    assert result.status == "success"
    assert result.context.transform == config
    assert result.context.pipeline == config.pipeline
    assert len(result.records) == 4
    assert {record.step.workers for record in result.records} == {0, 1}
    per_image = hashlib.sha256(bytes.fromhex(expected)).hexdigest()
    digest = hashlib.sha256(per_image.encode("ascii")).hexdigest()
    for record in result.records:
        assert record.parity is not None
        assert record.parity.verified == 1
        assert record.parity.pixels_sha256 == digest
    for name in ("runs.csv", "workers.csv"):
        with (directory / name).open(encoding="utf-8", newline="") as stream:
            contexts = {
                json.loads(row["context_json"])["pipeline"]
                for row in csv.DictReader(stream)
            }
        assert contexts == {config.pipeline}


def _check_manual_receipts(
    directory: Path, operation: str, mode: str, expected: str
) -> None:
    """Read durable Manual receipts and verify the real worker's PNG.

    Args:
        directory: Completed Manual execution receipt directory.
        operation: Versioned transform admitted by the API.
        mode: Independently specified output mode.
        expected: Exact decoded output for the input fixture.
    """
    admission = json.loads((directory / "admission.json").read_text("utf-8"))
    assert admission["pipeline"] == operation
    assert admission["config"] == {"width": 5, "height": 3, "output_format": "PNG"}
    result = inspect_execution(directory)
    assert result.state == "COMPLETED"
    assert result.counts["succeeded"] == 1
    outcome = result.items[0].outcome
    assert outcome is not None
    assert outcome.output_name is not None
    _check_png(directory / outcome.output_name, (5, 3), expected, mode)


@pytest.mark.parametrize(("transform_type", "mode", "expected"), FILTER_CASES)
def test_fixed_filter_is_selectable_from_the_installed_sequential_cli(
    tmp_path: Path,
    transform_type: type[TransformConfig],
    mode: str,
    expected: str,
) -> None:
    """Run the documented operation flag through the installed CLI entry point.

    Args:
        tmp_path: Test-owned input and output roots.
        transform_type: Fixed pipeline to execute.
        mode: Independently specified output mode.
        expected: Exact decoded output for the input fixture.
    """
    source = tmp_path / "input"
    source.mkdir()
    _save_pixels(source / "source.png", "RGB", (5, 3), IMPULSES)
    output = tmp_path / "output"
    completed = subprocess.run(  # noqa: S603 -- Fixed installed CLI module and test-owned paths.
        [
            sys.executable,
            "-I",
            "-m",
            "tachyron.cli",
            str(source),
            "--output",
            str(output),
            "--width",
            "5",
            "--height",
            "3",
            "--operation",
            transform_type.pipeline,
        ],
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    assert completed.returncode == 0, completed.stderr
    assert json.loads(completed.stdout)["pipeline"] == transform_type.pipeline
    _check_png(next(output.glob("*.png")), (5, 3), expected, mode)
