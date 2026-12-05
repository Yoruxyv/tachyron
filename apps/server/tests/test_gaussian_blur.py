# Copyright (c) 2026 Hans Valerie
"""Verify the fixed Gaussian pipeline at pixel, resource and persisted boundaries."""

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


def _check_png(path: Path, size: tuple[int, int], expected: str) -> None:
    """Decode the actual file and compare every normalized RGB sample.

    Args:
        path: Published PNG path.
        size: Expected output size.
        expected: Hexadecimal reference pixels independent of the processor.
    """
    with Image.open(path) as image:
        assert (image.format, image.mode, image.size) == ("PNG", "RGB", size)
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


def test_gaussian_blur_respects_pixel_cap_and_allocation_failure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Reject excess dimensions before output and report filter allocation failure.

    Args:
        tmp_path: Test-owned input and output roots.
        monkeypatch: Scope the injected Pillow allocation failure.
    """
    source = tmp_path / "input"
    source.mkdir()
    _save_pixels(source / "source.png", "RGB", (5, 3), IMPULSES)
    config = GaussianBlurTransformConfig(5, 3)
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


def test_gaussian_workspace_changes_pool_admission(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Exercise both benchmark schedules and Manual under controlled headroom.

    Args:
        tmp_path: Test-owned input and output roots.
        monkeypatch: Scope the synthetic host capacity snapshot.
    """
    environment = replace(
        example_experiment().context.environment,
        logical_cpus=8,
        cpu_affinity=tuple(range(8)),
        available_memory_mib=1600,
    )
    monkeypatch.setattr(
        resources, "capture_environment", Mock(return_value=environment)
    )
    monkeypatch.setattr(resources, "sys", Mock(platform="win32"))
    manifest = make_manifest(tmp_path / "input")
    raw_rgb = RgbTransformConfig(4096, 4096)
    blur = GaussianBlurTransformConfig(4096, 4096)
    assert blur != raw_rgb
    assert asdict(blur) == asdict(raw_rgb)
    assert blur.max_output_bytes() == raw_rgb.max_output_bytes()
    assert blur.extra_working_bytes == 128 * 1024**2 + 16 * 1024
    assert TransformConfig().extra_working_bytes == raw_rgb.extra_working_bytes == 0
    counts = (1, 2)
    compressed_bytes = max(entry.size_bytes for entry in manifest.entries)
    raw_capacity = resources.observe_resources(
        raw_rgb, 12, compressed_bytes, worker_counts=counts
    )
    blur_capacity = resources.observe_resources(
        blur, 12, compressed_bytes, worker_counts=counts
    )
    assert raw_capacity.memory_budget_mib == blur_capacity.memory_budget_mib == 800
    assert raw_capacity.candidates == (1, 2)
    assert blur_capacity.candidates == (1,)
    assert blur_capacity.estimated_worker_mib - raw_capacity.estimated_worker_mib == (
        blur.extra_working_bytes / 1024**2
    )

    for schedule in (
        BenchmarkConfig(tiny=True, repetitions=1),
        CustomBenchmarkConfig(tiny=True, repetitions=1, worker_counts=(2,)),
    ):
        with pytest.raises(BenchmarkCapacityError, match="host capacity"):
            run_experiment(manifest, tmp_path / "benchmark", blur, schedule)
    with pytest.raises(ProcessingError, match="host capacity") as refused:
        run_local(manifest.root, tmp_path / "manual", blur, 2)
    assert refused.value.code == "resource_limit"
    assert not (tmp_path / "benchmark").exists()
    assert not (tmp_path / "manual").exists()


@pytest.mark.spawn
def test_gaussian_benchmark_and_manual_preserve_real_spawn_outputs_and_identity(
    tmp_path: Path,
) -> None:
    """Keep exact parity, exported identity, and the Manual receipt through API paths.

    Args:
        tmp_path: Test-owned input, history, and output roots.
    """
    source = tmp_path / "input"
    source.mkdir()
    _save_pixels(source / "source.png", "RGB", (5, 3), IMPULSES)
    settings = Settings({"tiny": source}, tmp_path / "history")
    body: dict[str, object] = {**BODY, "operation": BLUR, "width": 5, "height": 3}
    with local_client(create_app(settings)) as client:
        response = client.post(
            "/api/jobs", json={**body, "worker_counts": [1], "include_sequential": True}
        )
        assert response.status_code == 202, response.text
        job = terminal(client, response.json()["id"])
        assert job.state == "COMPLETED"
        assert job.request.operation == BLUR
        coordinator = cast("Coordinator", client.app_state["coordinator"])
        directory = coordinator.directory / job.id / "experiment"
        _check_benchmark_exports(directory)
        detail = client.get(f"/api/benchmarks/{job.id}").json()
        assert detail["result"]["experiment"]["context"]["pipeline"] == BLUR
        assert (
            client.post(
                "/api/operations",
                json={"dataset_id": "tiny", "mode": "adaptive", "operation": BLUR},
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
                    "operation": BLUR,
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
                "operation": BLUR,
            },
        )
        assert accepted.status_code == 202, accepted.text
        snapshot = accepted.json()
        run_id = snapshot["run_id"]
        assert snapshot["operation"] == BLUR
        deadline = monotonic() + 20
        while snapshot["state"] in ("QUEUED", "RUNNING") and monotonic() < deadline:
            sleep(0.02)
            snapshot = client.get(f"/api/operations/{run_id}").json()
        assert snapshot["state"] == "COMPLETED", snapshot
        assert snapshot["operation"] == BLUR
        _check_manual_receipts(coordinator.directory / "operations" / run_id)
    with local_client(create_app(settings)) as restarted:
        assert (
            restarted.get("/api/benchmarks").json()[0]["job"]["request"]["operation"]
            == BLUR
        )
        assert restarted.get(f"/api/benchmarks/{job.id}").json() == detail


def _check_benchmark_exports(directory: Path) -> None:
    """Read the retained JSON and CSV and compare the decoded reference digest.

    Args:
        directory: Completed benchmark evidence directory.
    """
    result = read_experiment(directory / "runs.json")
    assert result.status == "success"
    assert result.context.transform == GaussianBlurTransformConfig(5, 3)
    assert result.context.pipeline == BLUR
    assert len(result.records) == 4
    assert {record.step.workers for record in result.records} == {0, 1}
    per_image = hashlib.sha256(bytes.fromhex(EXPECTED_IMPULSES)).hexdigest()
    expected = hashlib.sha256(per_image.encode("ascii")).hexdigest()
    for record in result.records:
        assert record.parity is not None
        assert record.parity.verified == 1
        assert record.parity.pixels_sha256 == expected
    for name in ("runs.csv", "workers.csv"):
        with (directory / name).open(encoding="utf-8", newline="") as stream:
            contexts = {
                json.loads(row["context_json"])["pipeline"]
                for row in csv.DictReader(stream)
            }
        assert contexts == {BLUR}


def _check_manual_receipts(directory: Path) -> None:
    """Read durable Manual receipts and verify the real worker's PNG.

    Args:
        directory: Completed Manual execution receipt directory.
    """
    admission = json.loads((directory / "admission.json").read_text("utf-8"))
    assert admission["pipeline"] == BLUR
    assert admission["config"] == {"width": 5, "height": 3, "output_format": "PNG"}
    result = inspect_execution(directory)
    assert result.state == "COMPLETED"
    assert result.counts["succeeded"] == 1
    outcome = result.items[0].outcome
    assert outcome is not None
    assert outcome.output_name is not None
    _check_png(directory / outcome.output_name, (5, 3), EXPECTED_IMPULSES)


def test_gaussian_blur_is_selectable_from_the_installed_sequential_cli(
    tmp_path: Path,
) -> None:
    """Run the documented operation flag through the installed CLI entry point.

    Args:
        tmp_path: Test-owned input and output roots.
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
            BLUR,
        ],
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    assert completed.returncode == 0, completed.stderr
    assert json.loads(completed.stdout)["pipeline"] == BLUR
    _check_png(next(output.glob("*.png")), (5, 3), EXPECTED_IMPULSES)
