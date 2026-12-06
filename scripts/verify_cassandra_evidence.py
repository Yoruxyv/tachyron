# Copyright (c) 2026 Hans Valerie
"""Recompute storage evidence with standard-library parsing and ring arithmetic."""

import json
import re
import sys
from collections.abc import Mapping
from hashlib import sha256
from math import isfinite
from pathlib import Path

# The standalone scripts can run from a checkout with only the standard library.
if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from apps.server.tachyron.distributed import cassandra_ring
from apps.server.tachyron.distributed.cassandra_ring import (
    _hex,
    _int,
    _items,
    _replicas,
    _require,
    record,
)

_CONFIG: dict[str, object] = {
    "dc": "datacenter1",
    "rf": 3,
    "serial": "LOCAL_SERIAL",
    "commit": "LOCAL_QUORUM",
}


def _stamp(value: object) -> float:
    if (
        type(value) not in (int, float)
        or not isinstance(value, (int, float))
        or not isfinite(value)
        or value <= 0
    ):
        raise ValueError("Invalid Cassandra evidence capture time")
    return value


def _trial(trial: Mapping[str, object]) -> None:
    phase, outcome = trial["phase"], trial["outcome"]
    replicas = _replicas(trial["replicas"])
    reachable = trial["reachable"]
    hosts: set[str] = set()
    if reachable is not None:
        entries = _items(reachable, 3)
        hosts = {_hex(host, 32) for host in entries}
        _require(
            len(entries) == len(hosts) and hosts <= replicas,
            "identified reachable replicas",
        )
    if phase in ("replica_down", "majority"):
        _require(
            len(hosts) == 2 and outcome == "applied",
            "unsupported majority progress claim",
        )
    elif phase == "minority":
        _require(
            len(hosts) == 1 and outcome in ("unavailable", "timeout"),
            "unsupported minority outcome claim",
        )
    elif phase == "reply_lost":
        _require(outcome == "indeterminate", "lost reply cannot establish an outcome")
    else:
        _require(
            phase == "healed" and len(hosts) == 3 and outcome == "serial_match",
            "unsupported healed claim",
        )
    if outcome in ("applied", "serial_match"):
        _hex(trial["row_digest"], 64)
    else:
        _require(trial["row_digest"] is None, "unconfirmed mutation digest")
    if trial.get("intended_digest") is not None:
        _require(phase == "reply_lost", "unexpected intended mutation digest")
        _hex(trial["intended_digest"], 64)


def _history(experiments: object, directory: Path | None) -> int:
    count = 0
    for item in _items(experiments, 4):
        experiment = record(item)
        _hex(experiment["ring_id"], 64)
        _stamp(experiment["captured_at"])
        artifacts = record(experiment["artifacts"])
        _require(0 < len(artifacts) <= 12, "missing historical artifact coverage")
        for name, digest in artifacts.items():
            _require(
                bool(re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_.-]{0,63}", name)),
                "invalid artifact name",
            )
            _hex(digest, 64)
        trials = _items(experiment["trials"], 40)
        count += _correlate(trials)
        if directory is not None:
            _archive(directory, experiment, artifacts, trials)
    return count


def _archive(
    directory: Path,
    experiment: Mapping[str, object],
    artifacts: Mapping[str, object],
    trials: list[object],
) -> None:
    name = str(experiment["placement_artifact"])
    _require(name in artifacts, "missing historical placement artifact")
    payloads = {
        name: _read_artifact(directory, name, digest)
        for name, digest in artifacts.items()
    }
    capture = record(json.loads(payloads[name]))
    _require(capture["ring_id"] == experiment["ring_id"], "historical ring identity")
    cassandra_ring.check_capture(capture)
    placements = {
        (row["workload"], row["shard"]): _replicas(row["replicas"])
        for row in map(record, _items(capture["placements"], 8))
    }
    for row in map(record, trials):
        _require(
            placements.get((row["workload"], row["shard"]))
            == _replicas(row["replicas"]),
            "historical exact-key placement",
        )


def _read_artifact(directory: Path, name: str, digest: object) -> bytes:
    root = directory.resolve()
    file = (root / name).resolve()
    _require(file.parent == root, "artifact outside archive")
    with file.open("rb") as stream:
        raw = stream.read(65537)
    _require(
        len(raw) <= 65536 and sha256(raw).hexdigest() == digest,
        "historical artifact checksum",
    )
    return raw


def _correlate(trials: list[object]) -> int:
    by_key: dict[tuple[str, int], list[dict[str, object]]] = {}
    for value in trials:
        trial = record(value)
        _trial(trial)
        key = (_hex(trial["workload"], 32), _int(trial["shard"], 16))
        by_key.setdefault(key, []).append(trial)
    for phases in by_key.values():
        names = {row["phase"] for row in phases}
        _require(len(names) == len(phases), "duplicated historical phase")
        _require(
            len({frozenset(_replicas(row["replicas"])) for row in phases}) == 1,
            "historical replica correlation",
        )
        confirmed = {row["row_digest"] for row in phases if row["outcome"] == "applied"}
        intended = {
            row["intended_digest"]
            for row in phases
            if row.get("intended_digest") is not None
        }
        winners = confirmed | intended
        healed = {
            row["row_digest"] for row in phases if row["outcome"] == "serial_match"
        }
        _require(
            len(winners) <= 1 and (not healed or healed == winners),
            "healed digest correlation",
        )
    return len(trials)


def _verify_capture(
    view: Mapping[str, object], reference: Path | None
) -> dict[str, object]:
    capture = view["capture"]
    if capture is None:
        _require(
            view["status"] in ("unavailable", "indeterminate") and reference is None,
            "withheld capture",
        )
        return {"placement_rows": 0, "operator_snapshot": "withheld"}
    raw = record(capture)
    scope = ("project", "deployment_id", "observer_scope")
    _require(all(view[key] == raw[key] for key in scope), "capture scope")
    age = _stamp(view["evaluated_at"]) - _stamp(raw["captured_at"])
    _require(
        age >= -2
        and 0 <= _stamp(raw["captured_at"]) - _stamp(raw["started_at"]) <= 120,
        "capture window",
    )
    count = cassandra_ring.check_capture(raw)
    expected = "observed" if raw["requested_partitions"] == count else "partial"
    _require(view["status"] == ("stale" if age > 60 else expected), "capture freshness")
    digest = _hex(view["capture_sha256"], 64)
    if reference is not None:
        with reference.open("rb") as stream:
            source = stream.read(65537)
        _require(
            len(source) <= 65536
            and sha256(source).hexdigest() == digest
            and json.loads(source) == raw,
            "operator snapshot contents",
        )
    return {
        "placement_rows": count,
        "operator_snapshot": "consistent" if reference else "reference_required",
    }


def verify_cassandra(
    data: Mapping[str, object],
    reference: Path | None,
    history_directory: Path | None = None,
) -> dict[str, object] | None:
    """Separate a structurally supported ring projection from historical claims."""
    if "cassandra" not in data and reference is None and history_directory is None:
        return None
    view = record(data.get("cassandra"))
    provenance = record(data["provenance"])
    _require(
        view["version"] == 1 and view["configured"] == _CONFIG,
        "versioned consistency contract",
    )
    _require(
        view["deployment_id"] == provenance["deployment_id"]
        and view["observer_scope"] == data["clock_scope"],
        "runtime observer scope",
    )
    if view["capture"] is not None:
        _require(
            record(view["capture"])["profile"] == data["mode"]
            and view["deployment_id"] is not None,
            "runtime deployment profile",
        )
    historical_trials = _history(view["history"], history_directory)
    return {
        **_verify_capture(view, reference),
        "historical_trials_checked": historical_trials,
        "historical_observations": "none"
        if historical_trials == 0
        else (
            "operator_artifacts_required"
            if history_directory is None
            else "artifact_digests_and_key_placement_matched"
        ),
    }
