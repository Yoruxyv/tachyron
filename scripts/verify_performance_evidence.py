# Copyright (c) 2026 Hans Valerie
"""Recompute matched performance independently of the dashboard implementation."""

import statistics
from collections import defaultdict
from dataclasses import dataclass
from math import isclose
from pathlib import Path
from typing import cast

if __package__:
    from .verify_performance_artifacts import read_document, verify_artifacts
else:
    from verify_performance_artifacts import read_document, verify_artifacts

_SLOTS = {
    "sequential": 1,
    "local1": 1,
    "local2": 2,
    "distributed1": 1,
    "distributed2": 2,
}
_TRIAL_FIELDS = {
    "mode",
    "block",
    "boundary",
    "started_ns",
    "finished_ns",
    "roster_ns",
    "startup_ns",
    "execution_ns",
    "participants",
    "outputs",
    "decoded_sha256",
    "reference_sha256",
}


def _record(value: object) -> dict[str, object]:
    if not isinstance(value, dict):
        raise TypeError("Expected a performance evidence object")
    return cast("dict[str, object]", value)


def _rows(value: object, limit: int) -> list[object]:
    if not isinstance(value, list):
        raise TypeError("Expected performance evidence rows")
    rows = cast("list[object]", value)
    if not 1 <= len(rows) <= limit:
        raise ValueError("Invalid performance evidence row count")
    return rows


def _integer(value: object, maximum: int = 2**53 - 1) -> int:
    if type(value) is not int or not 0 <= value <= maximum:
        raise ValueError("Invalid performance counter or clock mark")
    return value


def _optional(value: object) -> int | None:
    return None if value is None else _integer(value)


def _string(value: object, limit: int) -> str:
    if not isinstance(value, str) or not 1 <= len(value) <= limit:
        raise ValueError("Invalid performance text field")
    return value


def _digest(value: object, length: int = 64) -> str:
    text = _string(value, length)
    if len(text) != length or any(c not in "0123456789abcdef" for c in text):
        raise ValueError("Invalid performance digest")
    return text


@dataclass(frozen=True)
class Trial:
    """One exported trial. Only primary marks share the operator's clock."""

    mode: str
    block: int
    boundary: str
    start: int
    finish: int | None
    roster: int | None
    startup: int | None
    execution: int | None
    participants: int | None
    outputs: int
    decoded: str | None
    reference: str

    @classmethod
    def parse(cls, raw: dict[str, object]) -> "Trial":
        """Read a version-one trial and validate its independent scopes."""
        if raw.keys() - _TRIAL_FIELDS:
            raise ValueError("Unsupported field in matched performance trial")
        decoded = raw["decoded_sha256"]
        trial = cls(
            _string(raw["mode"], 20),
            _integer(raw["block"], 100),
            _string(raw["boundary"], 25),
            _integer(raw["started_ns"]),
            _optional(raw["finished_ns"]),
            _optional(raw.get("roster_ns")),
            _optional(raw.get("startup_ns")),
            _optional(raw.get("execution_ns")),
            _optional(raw.get("participants")),
            _integer(raw["outputs"], 1000),
            None if decoded is None else _digest(decoded),
            _digest(raw["reference_sha256"]),
        )
        trial.check_scope()
        return trial

    def check_scope(self) -> None:
        """Refuse claims incompatible with the clock marks or the mode."""
        if self.mode not in _SLOTS:
            raise ValueError("Unknown performance mode")
        if self.boundary not in (
            "received_outputs",
            "http_terminal_roster",
            "local_publication",
        ):
            raise ValueError("Invalid performance timing boundary")
        if self.finish is not None and self.start >= self.finish:
            raise ValueError("Performance duration must be positive")
        if self.roster is not None and (
            not self.mode.startswith("distributed")
            or self.boundary != "received_outputs"
            or self.finish is None
            or not self.start <= self.roster <= self.finish
        ):
            raise ValueError("Invalid performance roster phase")
        end = self.finish if self.roster is None else self.roster
        if (
            self.startup == 0
            or self.execution == 0
            or (
                self.execution is not None
                and end is not None
                and self.execution > end - self.start
            )
        ):
            raise ValueError("Performance execution or startup phase is out of scope")
        if (
            self.participants is not None
            and not 1 <= self.participants <= _SLOTS[self.mode]
        ):
            raise ValueError("Performance participation exceeds configured capacity")

    def elapsed(self, items: int, decoded: str) -> float | None:
        """Measure a complete, decoded-parity-qualified trial."""
        if self.finish is None or self.outputs != items or self.decoded != decoded:
            return None
        return (self.finish - self.start) / 1_000_000


@dataclass(frozen=True)
class Mode:
    """A mode and the eligible elapsed times indexed by experimental block."""

    trials: dict[int, Trial]
    times: dict[int, float]

    @property
    def boundary(self) -> str:
        """All trials for a mode must share a boundary."""
        return next(iter(self.trials.values())).boundary


def _group(trials: list[Trial], items: int, decoded: str) -> dict[str, Mode]:
    grouped: dict[str, dict[int, Trial]] = defaultdict(dict)
    for trial in trials:
        blocks = grouped[trial.mode]
        if trial.block in blocks or (
            blocks and next(iter(blocks.values())).boundary != trial.boundary
        ):
            raise ValueError("Duplicate block or mixed performance boundaries")
        blocks[trial.block] = trial
    return {
        name: Mode(
            blocks,
            {
                index: elapsed
                for index, trial in blocks.items()
                if (elapsed := trial.elapsed(items, decoded)) is not None
            },
        )
        for name, blocks in grouped.items()
    }


def _mean(values: list[float]) -> float:
    return float(statistics.mean(values))


def _percentile(values: list[float], rank: int, minimum: int) -> float | None:
    index = (rank * len(values) + 99) // 100 - 1
    return values[index] if len(values) >= minimum else None


def _phase(values: list[int | None]) -> dict[str, object]:
    present = [value for value in values if value is not None]
    return {
        "samples": len(present),
        "median_ms": statistics.median(present) / 1_000_000 if present else None,
    }


def _mode_view(name: str, group: Mode, items: int) -> dict[str, object]:
    samples = sorted(value for block, value in group.times.items() if block)
    warm = [group.trials[block] for block in group.times if block]
    participants = [
        trial.participants for trial in warm if trial.participants is not None
    ]
    downloads = [
        trial.finish - trial.roster
        if trial.finish is not None and trial.roster is not None
        else None
        for trial in warm
    ]
    count = len(samples)
    return {
        "mode": name,
        "boundary": group.boundary,
        "slots": _SLOTS[name],
        "participants": sorted(set(participants)),
        "participant_samples": len(participants),
        "warmup_verified": 0 in group.times,
        "censored": len(group.trials) - (0 in group.trials) - count,
        "samples": count,
        "mean_ms": _mean(samples) if samples else None,
        "median_ms": statistics.median(samples) if samples else None,
        "sd_ms": statistics.stdev(samples) if count > 1 else None,
        "images_per_second": 1000 * items / _mean(samples) if samples else None,
        "p50_ms": _percentile(samples, 50, 1),
        "p95_ms": _percentile(samples, 95, 20),
        "p99_ms": _percentile(samples, 99, 100),
        "startup": _phase([trial.startup for trial in warm]),
        "execution": _phase([trial.execution for trial in warm]),
        "download": _phase(downloads),
    }


def _paired_blocks(groups: list[Mode]) -> list[int]:
    if any(
        group.boundary != groups[0].boundary or 0 not in group.times for group in groups
    ):
        return []
    common = set(groups[0].times).intersection(*(group.times for group in groups[1:]))
    return sorted(common - {0}) if len(common) >= 6 else []


def _compare(candidate: Mode, baseline: Mode, blocks: list[int]) -> dict[str, object]:
    measured = [candidate.times[block] for block in blocks]
    reference = [baseline.times[block] for block in blocks]
    return {
        "blocks": len(blocks),
        "speedup": _mean(reference) / _mean(measured),
        "median_delta_ms": statistics.median(
            a - b for a, b in zip(measured, reference, strict=True)
        ),
    }


def _pair(
    name: str, baseline: str, groups: dict[str, Mode]
) -> dict[str, object] | None:
    if baseline == name or baseline not in groups:
        return None
    candidate, reference = groups[name], groups[baseline]
    blocks = _paired_blocks([candidate, reference])
    return _compare(candidate, reference, blocks) if blocks else None


def _fastest(name: str, groups: dict[str, Mode]) -> dict[str, object] | None:
    candidate = groups[name]
    locals_ = [
        mode
        for mode in ("local1", "local2")
        if mode in groups
        and groups[mode].boundary == candidate.boundary
        and 0 in groups[mode].times
    ]
    if not locals_:
        return None
    blocks = _paired_blocks([candidate, *(groups[mode] for mode in locals_)])
    if not blocks:
        return None
    fastest = min(
        locals_, key=lambda mode: _mean([groups[mode].times[i] for i in blocks])
    )
    return {"mode": fastest, **_compare(candidate, groups[fastest], blocks)}


def _dataset(
    raw: dict[str, object],
) -> tuple[dict[str, object], list[Trial]]:
    if raw.keys() - {
        "name",
        "decoded_sha256",
        "items",
        "input_bytes",
        "input_sha256",
        "trials",
    }:
        raise ValueError("Unsupported field in matched performance dataset")
    name = _string(raw["name"], 64)
    decoded = _digest(raw["decoded_sha256"])
    items = _integer(raw["items"], 1000)
    size = _integer(raw["input_bytes"])
    if not items or not size:
        raise ValueError("Empty performance dataset")
    trials = [Trial.parse(_record(row)) for row in _rows(raw["trials"], 110)]
    groups = _group(trials, items, decoded)
    modes: list[dict[str, object]] = []
    for mode, slots in _SLOTS.items():
        if mode in groups:
            modes.append(
                {
                    **_mode_view(mode, groups[mode], items),
                    "sequential": _pair(mode, "sequential", groups),
                    "equal_slots": _pair(mode, f"local{slots}", groups),
                    "fastest_local": _fastest(mode, groups),
                }
            )
    return {
        "name": name,
        "input_sha256": _digest(raw["input_sha256"]),
        "decoded_sha256": decoded,
        "items": items,
        "input_bytes": size,
        "modes": modes,
    }, trials


def _same_scalar(expected: object, claimed: object) -> bool:
    if isinstance(expected, float):
        return (
            isinstance(claimed, (float, int))
            and not isinstance(claimed, bool)
            and abs(claimed) <= 2**53
            and isclose(expected, claimed, rel_tol=1e-12, abs_tol=1e-12)
        )
    return type(expected) is type(claimed) and expected == claimed


def _view_error(field: str) -> ValueError:
    return ValueError(f"Matched performance projection mismatch at {field}")


def _check_mapping(expected: dict[str, object], claimed: object, field: str) -> None:
    if not isinstance(claimed, dict):
        raise _view_error(field)
    actual = cast("dict[str, object]", claimed)
    if expected.keys() != actual.keys():
        raise _view_error(field)
    for key, value in expected.items():
        _check_view(value, actual[key], f"{field}.{key}")


def _check_sequence(expected: list[object], claimed: object, field: str) -> None:
    if not isinstance(claimed, list):
        raise _view_error(field)
    actual = cast("list[object]", claimed)
    if len(expected) != len(actual):
        raise _view_error(field)
    for i, (value, other) in enumerate(zip(expected, actual, strict=True)):
        _check_view(value, other, f"{field}[{i}]")


def _check_view(expected: object, claimed: object, field: str = "view") -> None:
    if isinstance(expected, dict):
        _check_mapping(cast("dict[str, object]", expected), claimed, field)
    elif isinstance(expected, list):
        _check_sequence(cast("list[object]", expected), claimed, field)
    elif not _same_scalar(expected, claimed):
        raise _view_error(field)


def verify_performance(
    export: dict[str, object], directory: Path | None, view: Path | None
) -> dict[str, object] | None:
    """Return recomputed metrics and the exact level of external corroboration."""
    if "matched_performance" not in export:
        if directory is not None or view is not None:
            raise ValueError("No matched performance study to verify")
        return None
    raw = _record(export["matched_performance"])
    if raw.keys() - {
        "version",
        "pipeline",
        "revision",
        "host",
        "conditions",
        "datasets",
        "cold_storage_ready_ns",
    }:
        raise ValueError("Unsupported field in matched performance study")
    if (
        _integer(raw["version"]) != 1
        or raw["pipeline"] != "resize-grayscale-v1-256x256-lanczos-png"
    ):
        raise ValueError("Unsupported matched performance study")
    datasets = [_dataset(_record(row)) for row in _rows(raw["datasets"], 2)]
    cold = _optional(raw.get("cold_storage_ready_ns"))
    if cold == 0:
        raise ValueError("Separate storage readiness requires a positive duration")
    projection: dict[str, object] = {
        "version": 1,
        "study": {
            "version": 1,
            "revision": _digest(raw["revision"], 40),
            "host": _string(raw["host"], 160),
            "conditions": _string(raw["conditions"], 450),
            "pipeline": raw["pipeline"],
            "cold_storage_ready_ns": cold,
            "datasets": [dataset for dataset, _ in datasets],
        },
    }
    if view is not None:
        _check_view(projection, read_document(view))
    inputs = [(_string(dataset["name"], 64), trials) for dataset, trials in datasets]
    return {
        "statistics": "recomputed_from_export",
        "dashboard_projection": "matched" if view is not None else "not_supplied",
        "artifact_coverage": verify_artifacts(inputs, directory, cold),
        "recomputed": projection,
    }
