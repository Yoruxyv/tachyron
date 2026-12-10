# Copyright (c) 2026 Hans Valerie
"""A bounded, advisory-only forecast for one durable batch and worker epoch."""

from collections.abc import Mapping
from dataclasses import dataclass
from statistics import median

from tachyron.processing import DatasetManifest, TransformConfig
from tachyron.remote import wire
from tachyron.remote.coordinator import Claim, Session

_CLASSES = frozenset(("small", "large"))
_MAX_PROBES = 64
_MAX_EVALUATION = 64
_MAX_PER_CLASS = 4
_MIN_PER_CLASS = 3
_WINDOW_SECONDS = 90
_CONTACT_SECONDS = 12


@dataclass(frozen=True, slots=True)
class _Cohorts:
    calibration: dict[str, str]
    evaluation: dict[str, str]

    @classmethod
    def read(cls, manifest: DatasetManifest) -> "_Cohorts | None":
        if len(manifest.entries) > _MAX_PROBES + _MAX_EVALUATION:
            return None
        groups: dict[str, dict[str, str]] = {"calibration": {}, "evaluation": {}}
        digests: set[str] = set()
        for entry in manifest.entries:
            group, _, tail = entry.relative_path.partition("/")
            kind, sep, _ = tail.partition("/")
            if (
                group not in groups
                or not sep
                or kind not in _CLASSES
                or not entry.size_bytes
                or entry.sha256 in digests
                or (group == "calibration" and groups["evaluation"])
            ):
                return None
            digests.add(entry.sha256)
            groups[group][entry.relative_path] = kind
        probe, evaluation = groups["calibration"], groups["evaluation"]
        if (
            not 1 <= len(probe) <= _MAX_PROBES
            or not 1 <= len(evaluation) <= _MAX_EVALUATION
        ):
            return None
        if set(probe.values()) != set(evaluation.values()):
            return None
        return cls(probe, evaluation)


@dataclass(frozen=True, slots=True)
class _ActiveProbe:
    token: str
    kind: str
    started: float


def _predict(
    classes: list[str],
    medians: dict[str, dict[str, float]],
    ready: dict[str, float],
    first_worker: str,
) -> float:
    # The first evaluation claim is already owned. Project the rest in FIFO order.
    ready[first_worker] += medians[first_worker][classes[0]]
    finish = ready[first_worker]
    for kind in classes[1:]:
        worker = min(ready, key=ready.__getitem__)
        ready[worker] += medians[worker][kind]
        finish = max(finish, ready[worker])
    return finish


class CapacityCalibration:
    """Observe verified first attempts. All calls run under the batch lock."""

    def __init__(
        self,
        manifest: DatasetManifest,
        config: TransformConfig,
        roster: Mapping[str, str],
        boot: str,
        *,
        resumed: bool,
    ) -> None:
        self.cohorts = _Cohorts.read(manifest)
        self.roster = tuple(sorted(roster))
        self.boot = boot
        self.runtime = wire.runtime(config.pipeline)
        self.pipeline = config.pipeline
        self.dimensions = (config.width, config.height)
        self.manifest_digest = manifest.sha256
        self.reason = "resumed_batch" if resumed else None
        if self.cohorts is None:
            self.invalidate("invalid_cohorts")
        self.incarnations: dict[str, str] = {}
        self.started: float | None = None
        self.probes: dict[str, _ActiveProbe] = {}
        self.samples: dict[str, dict[str, list[float]]] = {
            worker: {} for worker in self.roster
        }
        self.evaluation_started: float | None = None
        self.evaluation_done: float | None = None
        self.completed_evaluation = 0
        self.forecast: float | None = None

    def invalidate(self, reason: str) -> None:
        """Keep the first fallback reason and withdraw numerical forecasts."""
        if self.reason is None:
            self.reason = reason
        self.forecast = None

    def membership(self, sessions: Mapping[str, Session]) -> None:
        """Detect even an incarnation change that occurs between task claims."""
        if self.reason is not None:
            return
        for worker, session in sessions.items():
            previous = self.incarnations.setdefault(worker, session.incarnation)
            if previous != session.incarnation:
                self.invalidate("membership_changed")
                return

    def _within_window(self, now: float) -> bool:
        if self.started is not None and now - self.started > _WINDOW_SECONDS:
            self.invalidate("observation_deadline")
        return self.reason is None

    def _available(self, sessions: Mapping[str, Session], now: float) -> bool:
        if len(sessions) != len(self.roster) or any(
            now - session.last_contact > _CONTACT_SECONDS
            for session in sessions.values()
        ):
            self.invalidate("worker_unavailable")
        return self.reason is None

    def _medians(self, classes: set[str]) -> dict[str, dict[str, float]] | None:
        for worker_samples in self.samples.values():
            if any(
                len(worker_samples.get(kind, ())) < _MIN_PER_CLASS for kind in classes
            ):
                self.invalidate("incomplete_samples")
                return None
        return {
            worker: {kind: median(values[kind]) for kind in sorted(classes)}
            for worker, values in self.samples.items()
        }

    def _freeze(
        self,
        cohorts: _Cohorts,
        worker: str,
        sessions: Mapping[str, Session],
        now: float,
    ) -> None:
        self.evaluation_started = now
        if not self._available(sessions, now):
            return
        medians = self._medians(set(cohorts.evaluation.values()))
        if medians is None:
            return
        ready = dict.fromkeys(self.roster, 0.0)
        for name, probe in self.probes.items():
            ready[name] = max(0.0, medians[name][probe.kind] - (now - probe.started))
        self.forecast = _predict(
            list(cohorts.evaluation.values()), medians, ready, worker
        )

    def claimed(
        self, claim: Claim, sessions: Mapping[str, Session], now: float
    ) -> None:
        """Time first attempts and freeze the forecast before any evaluation result."""
        if not self._within_window(now) or self.cohorts is None:
            return
        if self.started is None:
            self.started = now
        name = claim.entry.relative_path
        if claim.attempt != 1:
            self.invalidate("retried_attempt")
        elif name in self.cohorts.calibration:
            self.probes[claim.worker] = _ActiveProbe(
                claim.token, self.cohorts.calibration[name], now
            )
        elif self.evaluation_started is None:
            self._freeze(self.cohorts, claim.worker, sessions, now)

    def attempt_outcome(self, state: str) -> None:
        """Withdraw on a failed or inconclusive attempt."""
        if state != "succeeded":
            self.invalidate(
                "resource_limit" if state == "resource_limit" else "attempt_failed"
            )

    def _record_evaluation(self, sessions: Mapping[str, Session], now: float) -> None:
        if self._available(sessions, now):
            self.completed_evaluation += 1
            self.evaluation_done = now

    def exposed(
        self, claim: Claim, sessions: Mapping[str, Session], now: float
    ) -> None:
        """Count only successful publications in the current observation window."""
        if not self._within_window(now) or self.cohorts is None:
            return
        if claim.entry.relative_path in self.cohorts.evaluation:
            self._record_evaluation(sessions, now)
            return
        probe = self.probes.pop(claim.worker, None)
        if probe is None or probe.token != claim.token:
            self.invalidate("incomplete_samples")
            return
        if self.evaluation_started is not None:
            return
        samples = self.samples[claim.worker].setdefault(probe.kind, [])
        if len(samples) < _MAX_PER_CLASS:
            samples.append(now - probe.started)

    def report(
        self, sessions: Mapping[str, Session], now: float, *, stopped: bool
    ) -> dict[str, object]:
        """Summarize this historical run or report why fixed capacity was retained."""
        if stopped:
            self.invalidate("workload_stopped")
        self.membership(sessions)
        self._available(sessions, now)
        expected = len(self.cohorts.evaluation) if self.cohorts is not None else 0
        if self.completed_evaluation != expected or self.forecast is None:
            self.invalidate("incomplete_evaluation")
        counts = {
            worker: {kind: len(values) for kind, values in classes.items()}
            for worker, classes in self.samples.items()
        }
        data: dict[str, object] = {
            "type": "capacity_calibration",
            "version": 1,
            "status": "fallback" if self.reason is not None else "measured",
            "scope": self.boot,
            "manifest_sha256": self.manifest_digest,
            "pipeline": self.pipeline,
            "runtime": self.runtime,
            "dimensions": self.dimensions,
            "workers": self.roster,
            "sample_counts": counts,
            "evaluation_completed": self.completed_evaluation,
            "evaluation_expected": expected,
        }
        if self.reason is not None:
            data["reason"] = self.reason
        elif (
            self.evaluation_started is not None
            and self.evaluation_done is not None
            and self.forecast is not None
        ):
            elapsed = self.evaluation_done - self.evaluation_started
            data.update(
                predicted_seconds=self.forecast,
                elapsed_seconds=elapsed,
                absolute_error_seconds=abs(elapsed - self.forecast),
            )
        return data
