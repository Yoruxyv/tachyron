# Copyright (c) 2026 Hans Valerie
"""Verify matched-sample boundaries and coverage of historical comparisons."""

from pathlib import Path
from typing import cast

import pytest
from pydantic import ValidationError

from tachyron.distributed.matched_performance import (
    DatasetStudy,
    PerformanceStudy,
    Trial,
    performance_view,
    read_study,
)

_OUTPUT = "a" * 64


def _trial(mode: str, block: int, span: int, **change: object) -> Trial:
    return Trial.model_validate(
        {
            "mode": mode,
            "block": block,
            "boundary": "received_outputs",
            "started_ns": 312_000_000,
            "finished_ns": 312_000_000 + span * 1_000_000,
            "outputs": 10,
            "decoded_sha256": _OUTPUT,
            "reference_sha256": "9" * 64,
            **change,
        }
    )


def _study(trials: list[Trial]) -> PerformanceStudy:
    return PerformanceStudy(
        version=1,
        revision="b" * 40,
        host="Same host",
        conditions="Identical fixture and output requirements",
        pipeline="resize-grayscale-v1-256x256-lanczos-png",
        datasets=[
            DatasetStudy(
                name="Small",
                input_sha256="c" * 64,
                decoded_sha256=_OUTPUT,
                items=10,
                input_bytes=20,
                trials=trials,
            )
        ],
    )


def _mode(study: PerformanceStudy, mode: str) -> dict[str, object]:
    result = cast("dict[str, object]", performance_view(study)["study"])
    datasets = cast("list[dict[str, object]]", result["datasets"])
    rows = cast("list[dict[str, object]]", datasets[0]["modes"])
    return next(row for row in rows if row["mode"] == mode)


def test_paired_statistics_and_same_capacity_comparison() -> None:
    trials = [
        _trial(mode, block, span)
        for block in range(6)
        for mode, span in (
            ("sequential", 100),
            ("local1", 80),
            ("local2", 50),
            ("distributed1", 200),
        )
    ]
    row = _mode(_study(trials), "distributed1")
    assert row["samples"] == 5
    assert row["warmup_verified"] is True
    assert row["mean_ms"] == 200
    assert row["sd_ms"] == 0
    assert row["images_per_second"] == 50
    assert row["p95_ms"] is None
    assert row["p99_ms"] is None
    assert row["sequential"] == {"blocks": 5, "speedup": 0.5, "median_delta_ms": 100}
    assert row["equal_slots"] == {"blocks": 5, "speedup": 0.4, "median_delta_ms": 120}
    assert row["fastest_local"] == {
        "mode": "local2",
        "blocks": 5,
        "speedup": 0.25,
        "median_delta_ms": 150,
    }


@pytest.mark.parametrize(
    "reason", ["clock boundary", "decoded parity", "warm-up", "block overlap"]
)
def test_incomparable_candidates_do_not_receive_a_speedup(reason: str) -> None:
    baseline = [_trial("sequential", i, 10) for i in range(6)]
    trials: list[Trial] = []
    for block in range(6):
        if reason == "warm-up" and block == 0:
            continue
        change: dict[str, object] = {}
        if reason == "clock boundary":
            change["boundary"] = "http_terminal_roster"
        if reason == "decoded parity" and block == 1:
            change["decoded_sha256"] = "f" * 64
        index = 8 if reason == "block overlap" and block == 5 else block
        trials.append(_trial("distributed1", index, 20, **change))
    row = _mode(_study(baseline + trials), "distributed1")
    assert row["sequential"] is None
    assert row["censored"] == (1 if reason == "decoded parity" else 0)


def test_nearest_rank_coverage_and_unassigned_participation() -> None:
    row = _mode(_study([_trial("local1", i, i + 1) for i in range(21)]), "local1")
    assert row["p50_ms"] == 11
    assert row["p95_ms"] == 20
    assert row["p99_ms"] is None
    assert row["participants"] == []


def test_conflicting_blocks_and_invalid_marks_are_rejected() -> None:
    trial = _trial("local1", 1, 20)
    with pytest.raises(ValidationError, match="Ambiguous performance block"):
        _study([trial, trial])
    with pytest.raises(ValidationError, match="advance"):
        _trial("local1", 1, 0)
    with pytest.raises(ValidationError, match="capacity"):
        _trial("local1", 1, 5, participants=2)


def test_bounded_operator_file_supports_absence_and_replacement(tmp_path: Path) -> None:
    file = tmp_path / "matched-performance.json"
    assert read_study(root=tmp_path) is None
    study = _study([_trial("sequential", 0, 10)])
    file.write_text(study.model_dump_json(), encoding="utf8")
    assert read_study(root=tmp_path) == study
    file.write_bytes(b"x" * 131073)
    assert read_study(root=tmp_path) is None
