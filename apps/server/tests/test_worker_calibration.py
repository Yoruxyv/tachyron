# Copyright (c) 2026 Hans Valerie
"""Exercise separated cohorts, trustworthy samples, and advisory fallback."""

from hashlib import sha256
from pathlib import Path

import pytest

from tachyron.processing import DatasetManifest, ManifestEntry, TransformConfig
from tachyron.processing.models import DEFAULT_LIMITS
from tachyron.remote.calibration import CapacityCalibration
from tachyron.remote.coordinator import Claim, Session

_PINS = {"one": "1" * 64, "two": "2" * 64}


def _entries(*paths: str) -> DatasetManifest:
    return DatasetManifest(
        Path.cwd(),
        tuple(
            ManifestEntry(name, 1, sha256(name.encode()).hexdigest()) for name in paths
        ),
        "d" * 64,
        DEFAULT_LIMITS,
    )


def _claim(name: ManifestEntry, worker: str) -> Claim:
    return Claim(name, name.sha256, worker, "session", 100.0, attempt=1)


def _sessions() -> dict[str, Session]:
    return {
        "one": Session("first", "session", last_contact=8.0),
        "two": Session("second", "session", last_contact=8.0),
    }


def _cohort() -> DatasetManifest:
    return _entries(
        *(f"calibration/small/{n}.png" for n in range(8)),
        "evaluation/small/a.png",
        "evaluation/small/b.png",
    )


def _probe(
    run: CapacityCalibration,
    manifest: DatasetManifest,
    sessions: dict[str, Session],
) -> None:
    run.membership(sessions)
    for index, entry in enumerate(manifest.entries[:6]):
        worker = "one" if index % 2 == 0 else "two"
        claim = _claim(entry, worker)
        run.claimed(claim, sessions, float(index))
        run.exposed(claim, sessions, index + (1.0 if worker == "one" else 2.0))


def test_forecast_freezes_before_evaluation_and_excludes_late_probe() -> None:
    manifest, sessions = _cohort(), _sessions()
    run = CapacityCalibration(manifest, TransformConfig(), _PINS, "boot", resumed=False)
    _probe(run, manifest, sessions)
    pending = _claim(manifest.entries[6], "two")
    first, second = (_claim(entry, "one") for entry in manifest.entries[-2:])
    run.claimed(pending, sessions, 7.0)
    run.claimed(first, sessions, 8.0)
    forecast = run.forecast
    run.exposed(pending, sessions, 9.5)
    run.exposed(first, sessions, 9.5)
    run.claimed(second, sessions, 9.5)
    run.exposed(second, sessions, 11.5)
    summary = run.report(sessions, 12.0, stopped=False)
    assert summary["scope"] == "boot"
    assert summary["manifest_sha256"] == manifest.sha256
    assert summary["sample_counts"] == {"one": {"small": 3}, "two": {"small": 3}}
    assert forecast == pytest.approx(2.0)
    assert summary["predicted_seconds"] == pytest.approx(forecast)
    assert summary["elapsed_seconds"] == pytest.approx(3.5)
    assert summary["absolute_error_seconds"] == pytest.approx(1.5)
    assert summary["evaluation_completed"] == 2


@pytest.mark.parametrize(
    ("fault", "reason"),
    [
        ("missing", "incomplete_samples"),
        ("offline", "worker_unavailable"),
        ("replaced", "membership_changed"),
        ("load", "resource_limit"),
        ("time", "observation_deadline"),
        ("partial", "incomplete_evaluation"),
        ("stop", "workload_stopped"),
    ],
)
def test_advisory_withdraws_forecast_on_uncertain_evidence(
    fault: str, reason: str
) -> None:
    manifest, sessions = _cohort(), _sessions()
    run = CapacityCalibration(manifest, TransformConfig(), _PINS, "boot", resumed=False)
    if fault != "missing":
        _probe(run, manifest, sessions)
    if fault == "offline":
        sessions["two"].last_contact = -20
    first, second = (_claim(entry, "one") for entry in manifest.entries[-2:])
    run.claimed(first, sessions, 8)
    if fault == "replaced":
        sessions["one"] = Session("changed", "new", last_contact=8)
        run.membership(sessions)
    if fault == "load":
        run.invalidate("resource_limit")
    run.exposed(first, sessions, 120 if fault == "time" else 9)
    if fault not in {"partial", "time"}:
        run.claimed(second, sessions, 9)
        run.exposed(second, sessions, 10)
    report = run.report(sessions, 11, stopped=fault == "stop")
    assert report["status"] == "fallback"
    assert report["reason"] == reason
    assert "predicted_seconds" not in report


def test_cohorts_require_distinct_content_and_new_scope() -> None:
    paths = ("calibration/large/a.png", "evaluation/small/b.png")
    manifest = _entries(*paths)
    duplicate = DatasetManifest(
        manifest.root,
        (
            manifest.entries[0],
            ManifestEntry("evaluation/large/b.png", 1, manifest.entries[0].sha256),
        ),
        manifest.sha256,
        manifest.limits,
    )
    for candidate in (manifest, duplicate):
        run = CapacityCalibration(
            candidate, TransformConfig(), _PINS, "boot", resumed=False
        )
        assert run.report({}, 10, stopped=False)["reason"] == "invalid_cohorts"
    recovered = CapacityCalibration(
        _cohort(), TransformConfig(), _PINS, "new-boot", resumed=True
    )
    assert recovered.report({}, 10, stopped=False)["reason"] == "resumed_batch"
