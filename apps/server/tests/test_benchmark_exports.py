# Copyright (c) 2026 Hans Valerie
"""Benchmark export schemas, round trips and exclusive publication."""

import csv
import json
from dataclasses import replace
from hashlib import sha256
from pathlib import Path

import pytest

from tachyron.benchmarking import exports
from tachyron.benchmarking.exports import publish_exports, read_experiment
from tachyron.benchmarking.models import BenchmarkError
from tests.benchmark_helpers import example_experiment

EXPORTS = ("runs.json", "runs.csv", "workers.json", "workers.csv")


def test_json_roundtrip_csv_units_and_exclusive_publication(tmp_path: Path) -> None:
    """Check JSON roundtrip CSV units and exclusive publication.

    Args:
        tmp_path: Pytest-managed temporary workspace for the case.
    """
    experiment = example_experiment()
    publish_exports(experiment, tmp_path)
    assert read_experiment(tmp_path / "runs.json") == experiment
    manifest = json.loads((tmp_path / "experiment.json").read_text())
    assert manifest["status"] == "success"
    assert manifest["exports_sha256"] == {
        name: sha256((tmp_path / name).read_bytes()).hexdigest() for name in EXPORTS
    }
    with (tmp_path / "runs.csv").open(newline="", encoding="utf-8") as stream:
        rows = list(csv.DictReader(stream))
    assert len(rows) == 12
    assert rows[0]["cpu_mean_core_percent"] == ""
    assert rows[0]["actual_workers"] == ""
    assert rows[0]["context_id"] == experiment.context.digest
    assert "context_json" in rows[0]
    before = (tmp_path / "experiment.json").read_bytes()
    with pytest.raises(FileExistsError):
        publish_exports(experiment, tmp_path)
    assert (tmp_path / "experiment.json").read_bytes() == before


@pytest.mark.parametrize(
    "changed",
    ["transform", "environment", "context_id", "duplicate", "schema", "throughput"],
)
def test_import_rejects_incompatible_or_dishonest_evidence(
    tmp_path: Path, changed: str
) -> None:
    """Check import rejects incompatible or dishonest evidence.

    Args:
        tmp_path: Pytest-managed temporary workspace for the case.
        changed: Changed supplied by the current test fixture.
    """
    publish_exports(example_experiment(), tmp_path)
    path = tmp_path / "runs.json"
    data = json.loads(path.read_text())
    if changed == "transform":
        data["context"]["transform"]["width"] = 3
    elif changed == "environment":
        data["context"]["environment"]["os_name"] = "different"
    elif changed == "context_id":
        data["records"][0]["context_id"] = "f" * 64
    elif changed == "duplicate":
        data["records"][1] = data["records"][0]
    elif changed == "schema":
        data["schema_version"] = 100
    else:
        data["records"][0]["throughput_images_per_second"] = 999
    path.write_text(json.dumps(data), encoding="utf-8")
    with pytest.raises(BenchmarkError):
        read_experiment(path)


@pytest.mark.parametrize(
    ("failure_name", "error_type", "written"),
    [("workers.csv", OSError, 3), ("experiment.json", KeyboardInterrupt, 4)],
)
def test_failed_or_interrupted_export_never_publishes_a_completion_marker(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    failure_name: str,
    error_type: type[BaseException],
    written: int,
) -> None:
    """Retain earlier artifacts without marking an incomplete export published."""
    publish = exports.publish_bytes
    attempted: list[str] = []

    def fail(directory: Path, name: str, data: bytes) -> None:
        attempted.append(name)
        if name == failure_name:
            raise error_type("test publication fault")
        publish(directory, name, data)

    monkeypatch.setattr(exports, "publish_bytes", fail)
    with pytest.raises(error_type, match="test publication fault"):
        publish_exports(example_experiment(), tmp_path)
    assert attempted == [*EXPORTS[:written], failure_name]
    assert {path.name for path in tmp_path.iterdir()} == set(EXPORTS[:written])


@pytest.mark.parametrize(
    ("problem", "message"),
    [
        ("foreign_context", "Mixed context"),
        ("incomplete_success", "Experiment completion status"),
    ],
)
def test_publish_refuses_invalid_evidence_before_writing(
    tmp_path: Path, problem: str, message: str
) -> None:
    """Reject individually valid records that contradict the experiment."""
    experiment = example_experiment()
    records = experiment.records[:-1]
    if problem == "foreign_context":
        records = (*records, replace(experiment.records[-1], context_id="f" * 64))

    with pytest.raises(BenchmarkError, match=message):
        publish_exports(replace(experiment, records=records), tmp_path)

    assert not list(tmp_path.iterdir())


def test_empty_failed_evidence_produces_headers_without_a_fake_raw_run(
    tmp_path: Path,
) -> None:
    """Check empty failed evidence produces headers without a fake raw run.

    Args:
        tmp_path: Pytest-managed temporary workspace for the case.
    """
    publish_exports(
        replace(example_experiment(), records=(), status="failed"), tmp_path
    )
    with (tmp_path / "runs.csv").open(newline="", encoding="utf-8") as stream:
        rows = csv.DictReader(stream)
        assert rows.fieldnames is not None
        assert "elapsed_seconds" in rows.fieldnames
        assert list(rows) == []


def test_integer_numeric_metadata_roundtrips_without_hash_drift(tmp_path: Path) -> None:
    """Check integer numeric metadata roundtrips without hash drift.

    Args:
        tmp_path: Pytest-managed temporary workspace for the case.
    """
    original = example_experiment()
    context = replace(
        original.context,
        sampling_interval=1,
        environment=replace(original.context.environment, total_memory_mib=100),
    )
    experiment = replace(
        original,
        context=context,
        config=replace(original.config, sampling_interval=1),
        records=tuple(
            replace(record, context_id=context.digest) for record in original.records
        ),
    )
    publish_exports(experiment, tmp_path)
    assert read_experiment(tmp_path / "runs.json") == experiment
