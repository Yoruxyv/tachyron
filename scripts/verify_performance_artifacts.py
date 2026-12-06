# Copyright (c) 2026 Hans Valerie
"""Corroborate matched trials using the retained operator measurement files."""

import hashlib
import json
import re
from pathlib import Path
from typing import TYPE_CHECKING, cast

if TYPE_CHECKING:
    from .verify_performance_evidence import Trial

_PHASES = ("startup", "roster", "execution", "participants")


def _bytes(path: Path) -> bytes:
    with path.open("rb") as source:
        raw = source.read(1_048_577)
    if len(raw) > 1_048_576:
        raise ValueError("Performance evidence file exceeds its byte limit")
    return raw


def _object(raw: object) -> dict[str, object]:
    if not isinstance(raw, dict):
        raise TypeError("Expected a performance artifact object")
    return cast("dict[str, object]", raw)


def read_document(path: Path) -> dict[str, object]:
    """Read one bounded operator-supplied JSON document."""
    return _object(json.loads(_bytes(path)))


def _records(raw: object) -> list[dict[str, object]]:
    if not isinstance(raw, list):
        raise TypeError("Expected performance artifact rows")
    return [_object(row) for row in cast("list[object]", raw)]


def _seconds(value: object) -> int | float:
    if (
        isinstance(value, bool)
        or not isinstance(value, (float, int))
        or not 0 <= value < 2**53
    ):
        raise ValueError("Invalid performance clock")
    return value


def _matches(actual: object, declared: object, label: str) -> None:
    if type(actual) is not type(declared) or actual != declared:
        raise ValueError(f"Performance artifact contradicts {label}")


def _file(root: Path, name: str) -> Path:
    path = (root / name).resolve()
    if not path.is_relative_to(root) or (path.exists() and not path.is_file()):
        raise ValueError("Invalid path for a performance evidence file")
    return path


def _verify_trial(path: Path, cohort: str, trial: "Trial") -> dict[str, object]:
    if not path.is_file():
        raise ValueError(f"Missing raw performance trial: {path.name}")
    raw = _bytes(path)
    if hashlib.sha256(raw).hexdigest() != trial.reference:
        raise ValueError(f"Performance trial SHA-256 mismatch: {path.name}")
    data = _object(json.loads(raw))
    expected: dict[str, object] = {
        "fixture": cohort,
        "mode": trial.mode,
        "block": trial.block,
        "slots": 2 if trial.mode.endswith("2") else 1,
        "boundary": trial.boundary,
        "started_ns": trial.start,
        "received_ns": trial.finish,
        "ready_ns": trial.roster,
        "startup_ns": trial.startup,
        "outputs": trial.outputs,
        "decoded_set_sha256": trial.decoded,
    }
    for key, value in expected.items():
        actual = data.get(key, "received_outputs") if key == "boundary" else data[key]
        _matches(actual, value, f"{path.name} {key}")
    return data


def _local(data: dict[str, object], trial: "Trial") -> tuple[int | None, int | None]:
    execution = data["execution_ns"]
    if execution is not None and (type(execution) is not int or execution <= 0):
        raise ValueError("Invalid local engine observation")
    if trial.mode == "sequential":
        _matches(data["participants"], 1, "direct execution")
        return execution, 1
    workers = {
        row["instance_id"]
        for row in _records(data["events"])
        if row.get("type") == "task_started"
        and row.get("origin") == "child"
        and isinstance(row.get("instance_id"), str)
        and row["instance_id"]
    }
    return execution, len(workers) or None


def _coordinator_window(
    data: dict[str, object],
    release: dict[str, object],
    rows: dict[object, dict[str, object]],
) -> int | None:
    terminals = [
        row
        for row in _records(data["transitions"])
        if row.get("after_state") == "succeeded"
        and row["workload"] == release["workload"]
    ]
    if len(terminals) != len(rows):
        return None
    if len({row["ordinal"] for row in terminals}) != len(rows):
        raise ValueError("Duplicated terminal ordinal in performance evidence")
    for row in terminals:
        ordinal = row["ordinal"]
        if ordinal not in rows:
            raise ValueError("Unknown terminal ordinal in performance evidence")
        ledger = rows[ordinal]
        for field in ("revision", "attempt", "worker"):
            _matches(row[field], ledger[field], f"terminal {field}")
        if row["boot"] != release["boot"] or row["clock_scope"] != data["clock_scope"]:
            raise ValueError(
                "Performance execution crosses unrelated coordinator clocks"
            )
    opened = _seconds(release["elapsed_seconds"])
    clocks = [_seconds(row["elapsed_seconds"]) for row in terminals]
    if min(clocks) < opened:
        raise ValueError("Invalid coordinator execution marks")
    return round((max(clocks) - opened) * 1e9)


def _distributed(
    data: dict[str, object], trial: "Trial"
) -> tuple[int | None, int | None]:
    releases = _records(data["releases"])
    if len(releases) != 1:
        raise ValueError("Expected one release for a distributed performance trial")
    release = releases[0]
    succeeded = [
        row
        for row in _records(data["rows"])
        if row["workload"] == release["workload"] and row["state"] == "succeeded"
    ]
    if not succeeded or len(succeeded) < trial.outputs:
        return None, None
    rows = {row["ordinal"]: row for row in succeeded}
    if len(rows) != len(succeeded) or any(
        not isinstance(row["worker"], str) or not row["worker"] for row in succeeded
    ):
        raise ValueError("Invalid successful worker evidence")
    return _coordinator_window(data, release, rows), len(
        {row["worker"] for row in succeeded}
    )


def _verify_support(
    root: Path, stem: str, trial: "Trial", data: dict[str, object]
) -> dict[str, bool]:
    measured = data["participants"]
    if measured is not None:
        _matches(measured, trial.participants, f"{stem} participants")
    matched = {
        "startup": trial.startup is not None,
        "roster": trial.roster is not None,
        "execution": False,
        "participants": False,
    }
    distributed = trial.mode.startswith("distributed")
    suffix = "export" if distributed else "local"
    companion = _file(root, f"{stem}-{suffix}.json")
    if not companion.is_file():
        return matched
    context = read_document(companion)
    execution, participants = (
        _distributed(context, trial) if distributed else _local(context, trial)
    )
    for name, supported in (("execution", execution), ("participants", participants)):
        claimed = getattr(trial, name)
        if claimed is not None and supported is not None:
            _matches(supported, claimed, f"{stem} {name}")
            matched[name] = True
    return matched


def _verify_cold(root: Path | None, cold: int | None) -> str:
    if cold is None:
        return "not_declared"
    if (
        root is None
        or not (path := _file(root, "cold-storage-readiness.json")).is_file()
    ):
        return "not_corroborated"
    seconds = _seconds(read_document(path)["seconds"])
    if not 0 < seconds < 2**53 / 1e9:
        raise ValueError("Invalid separate storage-readiness observation")
    _matches(round(seconds * 1e9), cold, "separate storage readiness")
    return "matched_unhashed_readiness_record"


def _verify_cohort(
    root: Path, name: str, trials: list["Trial"]
) -> list[dict[str, bool]]:
    if not re.fullmatch(r"[a-z0-9][a-z0-9-]{0,63}", name):
        raise ValueError("Invalid performance artifact cohort name")
    support: list[dict[str, bool]] = []
    for trial in trials:
        stem = f"{name}-{trial.block}-{trial.mode}"
        data = _verify_trial(_file(root, f"{stem}-trial.json"), name, trial)
        support.append(_verify_support(root, stem, trial, data))
    return support


def _artifact_checks(
    root: Path, cohorts: list[tuple[str, list["Trial"]]]
) -> list[dict[str, bool]]:
    if not root.is_dir():
        raise ValueError("Performance artifacts must be supplied as a directory")
    if len({name.lower() for name, _ in cohorts}) != len(cohorts):
        raise ValueError("Duplicate performance artifact cohort")
    return [
        check
        for name, trials in cohorts
        for check in _verify_cohort(root, name.lower(), trials)
    ]


def verify_artifacts(
    cohorts: list[tuple[str, list["Trial"]]], directory: Path | None, cold: int | None
) -> dict[str, object]:
    """Check every requested primary artifact and count corroborated phase claims."""
    root = None if directory is None else directory.resolve(strict=True)
    checked = [] if root is None else _artifact_checks(root, cohorts)
    trials = [trial for _, rows in cohorts for trial in rows]
    coverage = {
        name: {
            "declared": sum(getattr(trial, name) is not None for trial in trials),
            "corroborated": sum(check[name] for check in checked),
        }
        for name in _PHASES
    }
    return {
        "referenced_trials": len(trials),
        "trial_artifacts": "all_sha256_matched" if root is not None else "not_supplied",
        "sha256_matched_trials": len(checked),
        "phases_and_participation": coverage,
        "cold_storage_startup": _verify_cold(root, cold),
        "decoded_output_pixels": "not_checked",
    }
