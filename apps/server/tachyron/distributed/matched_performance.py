# Copyright (c) 2026 Hans Valerie
"""Bounded historical observations and matched workload comparisons."""

from functools import lru_cache
from math import ceil
from pathlib import Path
from statistics import fmean, median, stdev
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from tachyron.processing.dataset import read_input
from tachyron.processing.models import ProcessingError, ResourceLimits

_ROOT = Path("/run/tachyron-topology")
_LIMIT = ResourceLimits(max_file_bytes=131072)
_Mode = Literal["sequential", "local1", "local2", "distributed1", "distributed2"]
_Boundary = Literal["received_outputs", "local_publication", "http_terminal_roster"]
_MODES: tuple[_Mode, ...] = (
    "sequential",
    "local1",
    "local2",
    "distributed1",
    "distributed2",
)
_CAPACITY = {
    "sequential": 1,
    "local1": 1,
    "local2": 2,
    "distributed1": 1,
    "distributed2": 2,
}
_NS = Annotated[int, Field(ge=0, lt=2**53)]
_Digest = Annotated[str, Field(pattern=r"^[0-9a-f]{64}$")]


class _Record(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class Trial(_Record):
    """One within-clock observation with separately scoped optional phases."""

    mode: _Mode
    block: int = Field(ge=0, le=100)
    boundary: _Boundary
    started_ns: _NS
    finished_ns: _NS | None
    roster_ns: _NS | None = None
    startup_ns: _NS | None = None
    execution_ns: _NS | None = None
    participants: int | None = Field(default=None, ge=1, le=2)
    outputs: int = Field(ge=0, le=1000)
    decoded_sha256: _Digest | None
    reference_sha256: _Digest

    @model_validator(mode="after")
    def consistent(self) -> "Trial":
        """Refuse contradictory marks and unsupported participation claims."""
        if self.finished_ns is not None and self.finished_ns <= self.started_ns:
            raise ValueError("Performance timing must advance within the trial")
        if self.roster_ns is not None and (
            self.mode not in ("distributed1", "distributed2")
            or self.finished_ns is None
            or self.boundary != "received_outputs"
            or not self.started_ns <= self.roster_ns <= self.finished_ns
        ):
            raise ValueError("Roster timestamp falls outside the timed trial")
        if self.startup_ns == 0 or self.execution_ns == 0:
            raise ValueError("A measured phase must have positive duration")
        end = self.roster_ns if self.roster_ns is not None else self.finished_ns
        if (
            end is not None
            and self.execution_ns is not None
            and self.execution_ns > end - self.started_ns
        ):
            raise ValueError("Execution duration exceeds the enclosing observation")
        if self.participants is not None and self.participants > _CAPACITY[self.mode]:
            raise ValueError("Observed participation exceeds configured capacity")
        return self

    @property
    def elapsed_ms(self) -> float | None:
        """Return duration within this trial's clock."""
        return (
            None
            if self.finished_ns is None
            else (self.finished_ns - self.started_ns) / 1e6
        )


class DatasetStudy(_Record):
    """One immutable input and expected output cohort."""

    name: str = Field(min_length=1, max_length=64)
    input_sha256: _Digest
    decoded_sha256: _Digest
    items: int = Field(ge=1, le=1000)
    input_bytes: int = Field(ge=1, lt=2**53)
    trials: list[Trial] = Field(min_length=1, max_length=110)

    @model_validator(mode="after")
    def unique_blocks(self) -> "DatasetStudy":
        """Enforce one trial per mode per block and a stable mode boundary."""
        seen: set[tuple[str, int]] = set()
        boundaries: dict[str, str] = {}
        for trial in self.trials:
            key = trial.mode, trial.block
            if (
                key in seen
                or boundaries.setdefault(trial.mode, trial.boundary) != trial.boundary
            ):
                raise ValueError("Ambiguous performance block or timing boundary")
            seen.add(key)
        return self

    def verified(self, trial: Trial) -> bool:
        """Only full output sets matching the expected decoded digest qualify."""
        return (
            trial.finished_ns is not None
            and trial.outputs == self.items
            and trial.decoded_sha256 == self.decoded_sha256
        )


class PerformanceStudy(_Record):
    """Operator-installed study. All rows share the declared experimental context."""

    version: Literal[1]
    revision: Annotated[str, Field(pattern=r"^[0-9a-f]{40}$")]
    host: str = Field(min_length=1, max_length=160)
    conditions: str = Field(min_length=1, max_length=450)
    pipeline: Literal["resize-grayscale-v1-256x256-lanczos-png"]
    cold_storage_ready_ns: Annotated[int, Field(ge=1, lt=2**53)] | None = None
    datasets: list[DatasetStudy] = Field(min_length=1, max_length=2)


def _durations(dataset: DatasetStudy, trials: list[Trial]) -> dict[int, float]:
    return {
        trial.block: elapsed
        for trial in trials
        if dataset.verified(trial) and (elapsed := trial.elapsed_ms) is not None
    }


def _paired(
    rows: dict[int, float], baseline: dict[int, float], same_boundary: bool
) -> dict[str, object] | None:
    paired = sorted((rows.keys() & baseline.keys()) - {0})
    if not same_boundary or len(paired) < 5 or 0 not in rows or 0 not in baseline:
        return None
    return {
        "blocks": len(paired),
        "speedup": fmean(baseline[i] for i in paired) / fmean(rows[i] for i in paired),
        "median_delta_ms": median(rows[i] - baseline[i] for i in paired),
    }


def _stats(values: list[float], items: int) -> dict[str, object]:
    values.sort()
    count = len(values)
    return {
        "samples": count,
        "mean_ms": fmean(values) if values else None,
        "median_ms": median(values) if values else None,
        "sd_ms": stdev(values) if count >= 2 else None,
        "images_per_second": items * count * 1000 / sum(values) if values else None,
        "p50_ms": values[ceil(count * 0.5) - 1] if count else None,
        "p95_ms": values[ceil(count * 0.95) - 1] if count >= 20 else None,
        "p99_ms": values[ceil(count * 0.99) - 1] if count >= 100 else None,
    }


def _phase(values: list[int]) -> dict[str, object]:
    return {
        "samples": len(values),
        "median_ms": median(values) / 1e6 if values else None,
    }


def _download_windows(trials: list[Trial]) -> list[int]:
    return [
        trial.finished_ns - trial.roster_ns
        for trial in trials
        if trial.finished_ns is not None and trial.roster_ns is not None
    ]


def _mode_metrics(
    dataset: DatasetStudy, mode: _Mode, trials: list[Trial]
) -> dict[str, object]:
    rows = _durations(dataset, trials)
    warm = [trial for trial in trials if trial.block in rows and trial.block != 0]
    participants = sorted(
        {trial.participants for trial in warm if trial.participants is not None}
    )
    return {
        "mode": mode,
        "boundary": trials[0].boundary,
        "slots": _CAPACITY[mode],
        "participants": participants,
        "participant_samples": sum(trial.participants is not None for trial in warm),
        "warmup_verified": 0 in rows,
        "censored": sum(trial.block != 0 for trial in trials) - len(warm),
        **_stats([rows[trial.block] for trial in warm], dataset.items),
        "startup": _phase(
            [trial.startup_ns for trial in warm if trial.startup_ns is not None]
        ),
        "execution": _phase(
            [trial.execution_ns for trial in warm if trial.execution_ns is not None]
        ),
        "download": _phase(_download_windows(warm)),
    }


def _compare_modes(dataset: DatasetStudy) -> list[dict[str, object]]:
    groups: dict[_Mode, list[Trial]] = {
        mode: [trial for trial in dataset.trials if trial.mode == mode]
        for mode in _MODES
    }
    rows: dict[_Mode, dict[int, float]] = {
        mode: _durations(dataset, group) for mode, group in groups.items()
    }
    summaries: list[dict[str, object]] = []
    for mode, group in groups.items():
        if not group:
            continue
        result = _mode_metrics(dataset, mode, group)
        comparisons: tuple[tuple[str, _Mode], ...] = (
            ("sequential", "sequential"),
            ("equal_slots", "local2" if _CAPACITY[mode] == 2 else "local1"),
        )
        for field, baseline in comparisons:
            reference = groups[baseline]
            result[field] = _paired(
                rows[mode],
                rows[baseline],
                mode != baseline
                and bool(reference)
                and group[0].boundary == reference[0].boundary,
            )
        result["fastest_local"] = _fastest_local(mode, groups, rows)
        summaries.append(result)
    return summaries


def _fastest_local(
    mode: _Mode, groups: dict[_Mode, list[Trial]], rows: dict[_Mode, dict[int, float]]
) -> dict[str, object] | None:
    compatible: tuple[_Mode, ...] = ("local1", "local2")
    baselines: list[_Mode] = [
        local
        for local in compatible
        if groups[local]
        and 0 in rows[local]
        and groups[local][0].boundary == groups[mode][0].boundary
    ]
    if not baselines:
        return None
    blocks = rows[mode].keys() & rows[baselines[0]].keys()
    if len(baselines) == 2:
        blocks &= rows[baselines[1]].keys()
    if len(blocks - {0}) < 5:
        return None
    fastest: _Mode = min(
        baselines, key=lambda local: fmean(rows[local][i] for i in sorted(blocks - {0}))
    )
    match = _paired({i: rows[mode][i] for i in blocks}, rows[fastest], True)
    return None if match is None else {"mode": fastest, **match}


@lru_cache(maxsize=2)
def _parse(raw: bytes) -> PerformanceStudy | None:
    try:
        return PerformanceStudy.model_validate_json(raw)
    except ValueError:
        return None


def read_study(*, root: Path = _ROOT) -> PerformanceStudy | None:
    """Load the bounded historical file from the existing operator mount."""
    try:
        return _parse(read_input(root, "matched-performance.json", _LIMIT))
    except (OSError, ProcessingError):
        return None


def performance_view(study: PerformanceStudy | None) -> dict[str, object]:
    """Derive statistics for display without reading live infrastructure."""
    if study is None:
        return {"version": 1, "study": None}
    return {
        "version": 1,
        "study": {
            **study.model_dump(exclude={"datasets"}),
            "datasets": [
                {
                    **dataset.model_dump(exclude={"trials"}),
                    "modes": _compare_modes(dataset),
                }
                for dataset in study.datasets
            ],
        },
    }
