# Copyright (c) 2026 Hans Valerie
"""Check matched performance arithmetic, eligibility and raw artifact binding."""

import hashlib
import json
from pathlib import Path
from typing import cast

import pytest

from scripts.recompute_distributed import main
from scripts.verify_performance_evidence import verify_performance

_DIGEST = "a" * 64


def _trial(
    mode: str = "sequential", block: int = 0, elapsed: int = 100
) -> dict[str, object]:
    return {
        "mode": mode,
        "block": block,
        "boundary": "received_outputs",
        "started_ns": 1_000_000_000,
        "finished_ns": 1_000_000_000 + elapsed * 1_000_000,
        "execution_ns": 30_000_000,
        "participants": 1,
        "outputs": 1,
        "decoded_sha256": _DIGEST,
        "reference_sha256": "b" * 64,
    }


def _evidence(trials: list[dict[str, object]]) -> dict[str, object]:
    return {
        "version": 1,
        "rows": [],
        "states": None,
        "attempts": None,
        "retries": None,
        "latencies": {},
        "samples": [],
        "node_resources": [],
        "matched_performance": {
            "version": 1,
            "revision": "c" * 40,
            "host": "Same host",
            "conditions": "Matched recorded conditions",
            "pipeline": "resize-grayscale-v1-256x256-lanczos-png",
            "datasets": [
                {
                    "name": "Small",
                    "input_sha256": "d" * 64,
                    "decoded_sha256": _DIGEST,
                    "items": 1,
                    "input_bytes": 24,
                    "trials": trials,
                }
            ],
        },
    }


def _check(
    trials: list[dict[str, object]],
    root: Path | None = None,
    view: Path | None = None,
) -> dict[str, object]:
    result = verify_performance(_evidence(trials), root, view)
    assert result is not None
    return result


def _write(path: Path, value: object) -> str:
    encoded = json.dumps(value).encode()
    path.write_bytes(encoded)
    return hashlib.sha256(encoded).hexdigest()


def _raw(directory: Path, trial: dict[str, object], **override: object) -> Path:
    path = directory / f"small-{trial['block']}-{trial['mode']}-trial.json"
    trial["reference_sha256"] = _write(
        path,
        {
            "fixture": "small",
            "mode": trial["mode"],
            "block": trial["block"],
            "slots": 2 if trial["mode"] in ("local2", "distributed2") else 1,
            "started_ns": trial["started_ns"],
            "received_ns": trial["finished_ns"],
            "ready_ns": trial.get("roster_ns"),
            "startup_ns": trial.get("startup_ns"),
            "outputs": trial["outputs"],
            "decoded_set_sha256": trial["decoded_sha256"],
            "participants": 1,
            **override,
        },
    )
    return path


def _modes(result: dict[str, object]) -> list[dict[str, object]]:
    return cast(
        "dict[str, dict[str, list[dict[str, list[dict[str, object]]]]]]",
        result["recomputed"],
    )["study"]["datasets"][0]["modes"]


def _coverage(result: dict[str, object]) -> dict[str, object]:
    return cast("dict[str, object]", result["artifact_coverage"])


def test_recomputes_coverage_and_paired_metrics_without_raw_artifacts() -> None:
    trials = [
        *(_trial("sequential", block, 100 + block) for block in range(6)),
        *(_trial("local1", block, 150) for block in range(6)),
        *(_trial("local2", block, 70) for block in range(6)),
        *(_trial("distributed2", block, 200) for block in range(6)),
    ]
    trials.append({**_trial("distributed2", 6, 1), "outputs": 0, "execution_ns": None})
    result = _check(trials)
    row = _modes(result)[-1]
    assert row["samples"] == row["participant_samples"] == 5
    assert row["censored"] == 1
    assert row["median_ms"] == row["p50_ms"] == 200
    assert row["p95_ms"] is row["p99_ms"] is None
    assert row["images_per_second"] == 5
    assert row["sequential"] == {"blocks": 5, "speedup": 0.515, "median_delta_ms": 97}
    assert row["equal_slots"] == {"blocks": 5, "speedup": 0.35, "median_delta_ms": 130}
    assert row["fastest_local"] == {
        "mode": "local2",
        **cast("dict[str, object]", row["equal_slots"]),
    }
    assert (
        _coverage(result)["trial_artifacts"],
        _coverage(result)["sha256_matched_trials"],
    ) == ("not_supplied", 0)
    assert _modes(result)[0]["sd_ms"] == pytest.approx(1.58113883)


@pytest.mark.parametrize(
    "field", ["median_ms", "p95_ms", "participant_samples", "execution", "sequential"]
)
def test_rejects_altered_projection_claim(tmp_path: Path, field: str) -> None:
    trials = [_trial("distributed1", block) for block in range(5)]
    result = _check(trials)
    path = tmp_path / "view.json"
    _write(path, result["recomputed"])
    assert _check(trials, view=path)["dashboard_projection"] == "matched"
    row = _modes(result)[0]
    replacement: dict[str, object] = {
        "execution": {"samples": 9, "median_ms": 35},
        "sequential": {"blocks": 4, "speedup": 1.1, "median_delta_ms": -5},
    }
    row[field] = replacement.get(field, 999)
    _write(path, result["recomputed"])
    with pytest.raises(ValueError, match=rf"projection mismatch .*{field}"):
        _check(trials, view=path)


@pytest.mark.parametrize(
    ("change", "reason"),
    [
        ({"finished_ns": 2}, "duration"),
        ({"reference_sha256": "fake"}, "digest"),
        ({"execution_ns": 120_000_000}, "phase"),
        ({"roster_ns": 1_050_000_000}, "roster"),
        ({"participants": 2}, "capacity"),
        ({"boundary": "cross_clock"}, "boundary"),
    ],
)
def test_rejects_invalid_trial_scope(change: dict[str, object], reason: str) -> None:
    with pytest.raises(ValueError, match=reason):
        _check([{**_trial(), **change}])


@pytest.mark.parametrize("field", ["decoded_sha256", "outputs"])
def test_nonmatching_output_is_censored(field: str) -> None:
    trial = _trial("sequential", 1)
    trial[field] = "e" * 64 if field == "decoded_sha256" else 0
    row = _modes(_check([trial]))[0]
    assert row["censored"] == 1
    assert row["samples"] == row["participant_samples"] == 0
    assert row["execution"] == {"samples": 0, "median_ms": None}


def test_shared_boundary_is_required_for_speedup() -> None:
    trials = [_trial("sequential", n) for n in range(6)]
    trials += [
        {**_trial("distributed1", n), "boundary": "http_terminal_roster"}
        for n in range(6)
    ]
    row = _modes(_check(trials))[-1]
    assert row["samples"] == 5
    assert row["sequential"] is None


def test_supported_tail_uses_nearest_rank() -> None:
    trials = [_trial("local1", block, 100 + block) for block in range(101)]
    row = _modes(_check(trials))[0]
    assert (row["samples"], row["p50_ms"], row["p95_ms"], row["p99_ms"]) == (
        100,
        150,
        195,
        199,
    )


def test_checks_raw_sha_and_distinguishes_missing_support(tmp_path: Path) -> None:
    trial = _trial("local2", 1)
    with pytest.raises(ValueError, match="Missing raw performance trial"):
        _check([trial], tmp_path)
    raw = _raw(tmp_path, trial, participants=None)
    result = _coverage(_check([trial], tmp_path))
    assert result["sha256_matched_trials"] == 1
    assert result["decoded_output_pixels"] == "not_checked"
    coverage = cast("dict[str, object]", result["phases_and_participation"])
    assert (
        coverage["execution"]
        == coverage["participants"]
        == {"declared": 1, "corroborated": 0}
    )
    _write(
        tmp_path / "small-1-local2-local.json",
        {
            "execution_ns": 30_000_000,
            "events": [
                {"type": "task_started", "origin": "child", "instance_id": "one"}
            ],
        },
    )
    coverage = cast(
        "dict[str, object]",
        _coverage(_check([trial], tmp_path))["phases_and_participation"],
    )
    assert (
        coverage["execution"]
        == coverage["participants"]
        == {"declared": 1, "corroborated": 1}
    )
    raw.write_bytes(raw.read_bytes() + b" ")
    with pytest.raises(ValueError, match="SHA-256 mismatch"):
        _check([trial], tmp_path)


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("received_ns", 1_090_000_000),
        ("decoded_set_sha256", "e" * 64),
        ("outputs", 0),
        ("fixture", "unrelated"),
    ],
)
def test_matching_hash_does_not_excuse_mismatched_measurement(
    tmp_path: Path, field: str, value: object
) -> None:
    trial = _trial(block=1)
    _raw(tmp_path, trial, **{field: value})
    with pytest.raises(ValueError, match=rf"contradicts .*{field}"):
        _check([trial], tmp_path)


def test_distributed_support_requires_same_boot_and_observer(tmp_path: Path) -> None:
    trial = _trial("distributed2", 1)
    trial["roster_ns"] = 1_080_000_000
    _raw(tmp_path, trial)
    rows: list[dict[str, object]] = [
        {
            "workload": "batch",
            "ordinal": 0,
            "state": "succeeded",
            "worker": "worker1",
            "attempt": 1,
            "revision": 2,
        }
    ]
    terminal: dict[str, object] = {
        **rows[0],
        "after_state": "succeeded",
        "elapsed_seconds": 0.03,
        "boot": "boot-a",
        "clock_scope": "observer",
    }
    context: dict[str, object] = {
        "clock_scope": "observer",
        "rows": rows,
        "transitions": [terminal],
        "releases": [{"workload": "batch", "elapsed_seconds": 0, "boot": "boot-a"}],
    }
    path = tmp_path / "small-1-distributed2-export.json"
    _write(path, context)
    result = _coverage(_check([trial], tmp_path))
    coverage = cast("dict[str, object]", result["phases_and_participation"])
    assert (
        coverage["execution"]
        == coverage["participants"]
        == {"declared": 1, "corroborated": 1}
    )
    terminal["boot"] = "boot-b"
    _write(path, context)
    with pytest.raises(ValueError, match="unrelated coordinator clocks"):
        _check([trial], tmp_path)


def test_cli_adds_matched_section_without_overstating_verification(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    path = tmp_path / "evidence.json"
    _write(path, _evidence([_trial()]))
    monkeypatch.setattr("sys.argv", ["recompute_distributed.py", str(path)])
    main()
    verified = json.loads(capsys.readouterr().out)
    assert verified["d5_measurements_verified"]
    assert "verified" not in verified
    assert (
        verified["matched_performance_verification"]["dashboard_projection"]
        == "not_supplied"
    )
