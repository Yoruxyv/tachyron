# Copyright (c) 2026 Hans Valerie
"""Full-workload selection, receipt replay and API authorization regressions."""

import json
from collections.abc import Callable
from dataclasses import replace
from pathlib import Path
from unittest.mock import Mock
from uuid import uuid4

import pytest

from tachyron.api import create_app
from tachyron.benchmarking.provenance import capture_environment
from tachyron.execution import adaptive, reuse, runner
from tachyron.execution.adaptive_storage import read_adaptive_receipt
from tachyron.execution.calibration import Trial
from tachyron.execution.full_calibration import (
    FULL_MODE,
    full_schedule,
    select_full_workers,
)
from tachyron.execution.resources import Resources
from tachyron.jobs import operations
from tachyron.processing import (
    DatasetManifest,
    ImageOutcome,
    ProcessingError,
    TransformConfig,
)
from tachyron.processing.processor import process_image
from tachyron.settings import Settings
from tachyron.workers.operational import PoolAccounting
from tachyron.workers.telemetry import WorkerTelemetry
from tests.job_helpers import local_client
from tests.test_adaptive_sampling import image_dataset
from tests.test_api_operations import _submit, _wait
from tests.test_calibration import observations
from tests.test_progressive_calibration import resign


def test_six_balanced_pairs_require_complete_strict_gain() -> None:
    """A weaker block, stopped prefix or unavailable resource evidence abstains."""
    identifier = str(uuid4())
    schedule = full_schedule(identifier)
    assert sum(schedule[i][0] == 1 for i in range(0, 12, 2)) == 3
    trials = tuple(
        Trial(
            i,
            worker,
            30,
            pair,
            "manifest",
            str(i),
            "COMPLETED",
            None,
            10.0 if worker == 1 else 5.0,
            observations(),
            (1, 4),
            4096,
        )
        for i, (worker, pair) in enumerate(schedule)
    )
    assert select_full_workers(trials, identifier, None).status == "SELECTED"
    assert select_full_workers(trials[:-1], identifier, None).status == "INCONCLUSIVE"
    assert (
        select_full_workers(trials, identifier, "calibration_stopped").status
        == "INCONCLUSIVE"
    )
    candidate = next(t for t in trials if t.workers == 4)
    for invalid in (
        replace(candidate, seconds=9),
        replace(candidate, memory_budget_mib=1),
    ):
        changed = tuple(invalid if trial == candidate else trial for trial in trials)
        assert select_full_workers(changed, identifier, None).status == "INCONCLUSIVE"


@pytest.mark.parametrize("candidate_seconds", [0.35, 1.0, 130.0])
def test_full_api_writes_and_replays_only_complete_matched_evidence(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, candidate_seconds: float
) -> None:
    """Use real admission, output records and receipt replay with a synthetic test clock."""
    now = 0.0

    def account(
        manifest: DatasetManifest,
        directory: Path,
        config: TransformConfig,
        workers: int,
        *,
        cancelled: Callable[[], bool],
        on_outcome: Callable[[int, ImageOutcome], None],
        telemetry: WorkerTelemetry | None = None,
    ) -> PoolAccounting:
        nonlocal now
        results = tuple(
            process_image(manifest.root, entry, directory, config, manifest.limits)
            for entry in manifest.entries
        )
        for i, outcome in enumerate(results):
            on_outcome(i, outcome)
        now += 1.0 if workers == 1 else candidate_seconds
        return PoolAccounting(results, frozenset(), cancelled(), None)

    resources = Resources(
        capture_environment(),
        None,
        None,
        "unsupported_platform_constraints",
        4096.0,
        100.0,
        (1, 4),
    )
    for module in (adaptive, reuse):
        monkeypatch.setattr(module, "observe_resources", Mock(return_value=resources))
    for module in (adaptive, operations, runner):
        monkeypatch.setattr(module, "perf_counter", lambda: now)
    monkeypatch.setattr(adaptive.Sampler, "start", Mock())
    monkeypatch.setattr(adaptive.Sampler, "stop", Mock(return_value=observations()))
    monkeypatch.setattr(runner, "run_accounted", account)
    source = image_dataset(tmp_path / "source", 3)
    different = image_dataset(tmp_path / "different", 4)
    oversize = image_dataset(tmp_path / "oversize", 41)
    history = tmp_path / "history"
    settings = Settings(
        {"work": source, "other": different, "oversize": oversize}, history
    )
    authorized: dict[str, object] = {
        "dataset_id": "work",
        "mode": "full-calibration",
        "width": 2,
        "height": 2,
    }
    with local_client(create_app(settings)) as client:
        assert (
            client.post(
                "/api/operations", json={**authorized, "dataset_id": "oversize"}
            ).status_code
            == 422
        )
        assert (
            client.post(
                "/api/operations", json={**authorized, "workers": 4}
            ).status_code
            == 422
        )
        path, admitted = _submit(client, authorized)
        terminal = _wait(client, path, lambda item: item.state == "COMPLETED")
        directory = history / "operations" / admitted.run_id
        receipt = read_adaptive_receipt(directory)
        assert receipt.completed
        assert receipt.calibration is not None
        assert receipt.mode == FULL_MODE
        assert receipt.execution_id == terminal.final_execution_id
        trials = receipt.calibration.trials
        decision = receipt.calibration.selection
        assert all(
            t.sample_sha256 == admitted.manifest_sha256 and t.sample_count == 3
            for t in trials
        )
        assert len(trials) == (
            12 if candidate_seconds < 120 else terminal.calibration_trials_finished
        )
        if candidate_seconds >= 120:
            assert 0 < len(trials) < 12
            assert decision.reason == "calibration_stopped"
        replay: dict[str, object] = {
            "dataset_id": "work",
            "mode": "reuse",
            "calibration_id": admitted.run_id,
        }
        path, _ = _submit(client, replay)
        terminal = _wait(
            client, path, lambda item: item.state in {"COMPLETED", "FAILED"}
        )
        if candidate_seconds >= 1.0:
            assert decision.status == "INCONCLUSIVE"
            assert terminal.error_code == "calibration_unselected"
            assert terminal.pool is None
            return

        assert decision.status == "SELECTED"
        assert terminal.state == "COMPLETED"
        assert terminal.calibration_trials_finished == 0
        assert terminal.progress["succeeded"] == 3
        assert terminal.pool is not None
        assert terminal.pool.requested_workers == 4
        path, _ = _submit(client, {**replay, "dataset_id": "other"})
        refused = _wait(client, path, lambda item: item.state == "FAILED")
        assert refused.error_code == "calibration_incompatible"
        assert refused.pool is None

        record = directory / "trial-000" / "records" / "00000.json"
        raw = record.read_bytes()
        record.write_text("{}")
        with pytest.raises(ProcessingError, match="invalid or unavailable"):
            read_adaptive_receipt(directory)
        record.write_bytes(raw)
        report = json.loads((directory / "adaptive.json").read_bytes())
        report["calibration"]["trials"][0]["seconds"] += 0.1
        resign(directory, report)
        path, _ = _submit(client, replay)
        invalid = _wait(client, path, lambda item: item.state == "FAILED")
        assert invalid.error_code == "calibration_invalid"
        assert invalid.pool is None
