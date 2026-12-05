# Copyright (c) 2026 Hans Valerie
"""Exact independent pixel fixtures and disk admission for Edge Detection."""

from pathlib import Path
from unittest.mock import Mock

import pytest
from PIL import Image

from tachyron.execution import run_local, runner
from tachyron.processing import (
    EdgeDetectionTransformConfig,
    ProcessingError,
    TransformConfig,
    build_manifest,
    run_sequential,
)
from tests.benchmark_helpers import make_manifest


# References use integer luma, then 8 * center - sum(eight neighbors), with
# clipping and copied borders. The resized checker uses known Lanczos samples.
@pytest.mark.parametrize(
    ("mode", "source_size", "size", "pixels", "expected"),
    [
        pytest.param(
            "L",
            (5, 4),
            (5, 4),
            "4d" * 20,
            "4d4d4d4d4d4d0000004d4d0000004d4d4d4d4d4d",
            id="constant-interior-and-copied-border",
        ),
        pytest.param(
            "L",
            (7, 5),
            (7, 5),
            "e6606060606060606060606060606060fc606065606060606060606060606060606060",
            "e6606060606060600000000000606000ff000028606000000000006060606060606060",
            id="impulses-and-both-clips",
        ),
        pytest.param(
            "L",
            (5, 5),
            (5, 5),
            "1414202020" * 5,
            "14142020201400240020140024002014002400201414202020",
            id="vertical-step",
        ),
        pytest.param(
            "L",
            (5, 5),
            (5, 5),
            "14" * 10 + "20" * 15,
            "14141414141400000014202424242020000000202020202020",
            id="horizontal-step",
        ),
        pytest.param(
            "L",
            (5, 5),
            (5, 5),
            "c8c8c8c8c811c8c8c8c81111c8c8c8111111c8c811111111c8",
            "c8c8c8c8c811ffb700c81100ffb7c8110000ffc811111111c8",
            id="diagonal-step",
        ),
        pytest.param(
            "RGB",
            (3, 4),
            (7, 5),
            "0450d2dc2805" * 6,
            "5249545d5449525d13000000135d58000101010058520011311100525d594e4a4e595d",
            id="resized-color-checker-then-luma-then-filter",
        ),
        pytest.param(
            "RGBA",
            (3, 3),
            (3, 3),
            "5a14c8009d0d418000ff00ff1482c8ffffffff008cbe0e801400dfff90118b808de762ff",
            "ff9e9669ffcc1fa2bd",
            id="opaque-white-composite",
        ),
        pytest.param(
            "P",
            (3, 3),
            (3, 3),
            "000100010001000100",
            "ff55ff55ff55ff55ff",
            id="transparent-palette",
        ),
        pytest.param("L", (5, 1), (5, 1), "010a1e46c8", "010a1e46c8", id="one-row"),
        pytest.param("L", (1, 5), (1, 5), "010a1e46c8", "010a1e46c8", id="one-column"),
        pytest.param(
            "L", (2, 3), (2, 3), "08f01554a506", "08f01554a506", id="two-columns"
        ),
        pytest.param("RGB", (1, 1), (1, 1), "166beb", "60", id="one-color-pixel"),
    ],
)
def test_edge_detection_matches_independent_pixels(
    tmp_path: Path,
    mode: str,
    source_size: tuple[int, int],
    size: tuple[int, int],
    pixels: str,
    expected: str,
) -> None:
    """Check every byte of a real PNG against a frozen mathematical reference.

    Args:
        tmp_path: Isolated input and publication directories.
        mode: Source PNG mode.
        source_size: Source dimensions before processing.
        size: Requested output dimensions.
        pixels: Input fixture bytes.
        expected: Independently calculated output luma samples.
    """
    source = tmp_path / "input"
    source.mkdir()
    with Image.frombytes(mode, source_size, bytes.fromhex(pixels)) as image:
        if mode == "P":
            image.putpalette(bytes((90, 20, 200, 9, 130, 50)))
            image.info["transparency"] = 0
        image.save(source / "source.png")
    result = run_sequential(
        build_manifest(source), tmp_path / "output", EdgeDetectionTransformConfig(*size)
    )
    assert (result.succeeded, result.failed) == (1, 0)
    assert result.to_dict()["pipeline"] == "resize-edge-detection-v1"
    outcome = result.outcomes[0]
    assert outcome.input_size == source_size
    assert outcome.output_name is not None
    with Image.open(result.output_dir / outcome.output_name) as image:
        assert (image.format, image.mode, image.size) == ("PNG", "L", size)
        assert getattr(image, "n_frames", 1) == 1
        assert not image.info
        assert image.tobytes() == bytes.fromhex(expected)


def test_edge_detection_disk_admission_uses_grayscale_bytes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Admit at the single-channel threshold and refuse one byte below it.

    Args:
        tmp_path: Test-owned input and output workspace.
        monkeypatch: Scope the controlled disk headroom.
    """
    manifest = make_manifest(tmp_path / "input")
    config = EdgeDetectionTransformConfig(5, 3)
    output = tmp_path / "manual"
    required = 64 * 1024**2 + 2 * 5 * 3 * len(manifest.entries)
    disk = Mock(return_value=Mock(free=required))
    monkeypatch.setattr(runner.shutil, "disk_usage", disk)
    runner._admit(manifest, output, TransformConfig(5, 3))
    runner._admit(manifest, output, config)
    disk.return_value.free = required - 1
    with pytest.raises(ProcessingError, match="disk headroom") as refused:
        run_local(manifest.root, output, config, 1)
    assert refused.value.code == "resource_limit"
    assert not output.exists()
