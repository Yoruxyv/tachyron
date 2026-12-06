# Copyright (c) 2026 Hans Valerie
"""Independently verify a browser-exported Tachyron distributed evidence JSON."""

import argparse
import json
import sys
from collections import Counter
from itertools import pairwise
from math import isclose
from pathlib import Path
from typing import NotRequired, TypedDict, cast
from uuid import UUID

_SOURCE_KINDS = {
    "configuration": "configuration",
    "ledger": "runtime",
    "workers": "runtime",
    "broker": "runtime",
    "logical_backlog": "historical",
    "node_resources": "runtime",
}


class Task(TypedDict):
    state: str
    attempt: int


class Point(TypedDict):
    elapsed_seconds: float
    committed_successes: int | None


class Boundary(TypedDict):
    kind: str
    clock_scope: str
    started_seconds: float | None
    ended_seconds: float | None


class Gauge(TypedDict):
    boot: str
    start_ticks: int
    usage_us: int
    uptime_us: int


class Node(TypedDict):
    cpu_core_percent: NotRequired[float | None]
    current: NotRequired[Gauge]
    previous: NotRequired[Gauge]


class Distribution(TypedDict):
    observations: int
    samples: int
    censored: int
    p50: float | None
    p95: float | None
    p99: float | None


class Backlog(TypedDict):
    status: str
    logical_backlog: int | None
    distinct_ids: NotRequired[int]
    known_pending: NotRequired[int]
    unknown: NotRequired[int]
    conflicts: NotRequired[int]
    records: NotRequired[dict[str, str]]
    variant_counts: NotRequired[dict[str, int]]


class Evidence(TypedDict):
    version: int
    clock_scope: str
    mode: NotRequired[str]
    provenance: NotRequired[object]
    rows: list[Task]
    samples: list[Point]
    states: dict[str, int] | None
    attempts: int | None
    retries: int | None
    logical_backlog: Backlog | None
    latency_intervals: list[Boundary]
    latencies: dict[str, Distribution]
    node_resources: list[Node]


def _quantile(values: list[float], numerator: int, minimum: int) -> float | None:
    if len(values) < minimum:
        return None
    return values[(len(values) * numerator + 99) // 100 - 1]


def _equal(actual: object, expected: object) -> None:
    if actual != expected:
        raise ValueError(f"Evidence mismatch: {actual!r} != {expected!r}")


def _verify_backlog(backlog: Backlog | None) -> None:
    if backlog is None or "records" not in backlog:
        return
    counts = Counter(backlog["records"].values())
    _equal(len(backlog["records"]), backlog.get("distinct_ids"))
    _equal(counts["pending"], backlog.get("known_pending"))
    _equal(counts["unknown"], backlog.get("unknown"))
    variants = backlog.get("variant_counts", {})
    conflicts = sum(
        variants.get(key, 1) > 1 or state == "conflict"
        for key, state in backlog["records"].items()
    )
    _equal(conflicts, backlog.get("conflicts"))
    _equal(
        backlog["logical_backlog"],
        counts["pending"] if backlog["status"] == "verified" else None,
    )


def _verify_latencies(data: Evidence) -> None:
    for kind, reported in data["latencies"].items():
        intervals = [
            row
            for row in data["latency_intervals"]
            if row["kind"] == kind and row["clock_scope"] == data["clock_scope"]
        ]
        values = sorted(
            row["ended_seconds"] - row["started_seconds"]
            for row in intervals
            if row["started_seconds"] is not None
            and row["ended_seconds"] is not None
            and row["ended_seconds"] >= row["started_seconds"]
        )
        _equal(reported["observations"], len(intervals))
        _equal(reported["samples"], len(values))
        _equal(reported["censored"], len(intervals) - len(values))
        _equal(reported["p50"], _quantile(values, 50, 1))
        _equal(reported["p95"], _quantile(values, 95, 20))
        _equal(reported["p99"], _quantile(values, 99, 100))


def _verify_node(node: Node) -> None:
    measure = node.get("cpu_core_percent")
    if measure is None:
        return
    previous, current = node.get("previous"), node.get("current")
    if previous is None or current is None:
        raise ValueError("CPU reading is missing its raw samples")
    _equal(current["boot"], previous["boot"])
    _equal(current["start_ticks"], previous["start_ticks"])
    used = current["usage_us"] - previous["usage_us"]
    elapsed = current["uptime_us"] - previous["uptime_us"]
    if not 0 < elapsed <= 90_000_000 or used < 0:
        raise ValueError("CPU rate crosses an invalid sampling interval")
    if not isclose(measure, used / elapsed * 100):
        raise ValueError("CPU rate differs from raw cgroup counters")


def _output_rates(samples: list[Point]) -> list[float]:
    rates: list[float] = []
    for old, new in pairwise(samples):
        elapsed = new["elapsed_seconds"] - old["elapsed_seconds"]
        a, b = old["committed_successes"], new["committed_successes"]
        if 0 < elapsed <= 5 and a is not None and b is not None and b >= a:
            rates.append((b - a) / elapsed)
    return rates


def recompute(data: Evidence) -> dict[str, object]:
    """Check exported claims using only raw rows, clocks, and counters."""
    _equal(data["version"], 1)
    rows = data.get("rows", [])
    _equal(
        data["states"], dict(Counter(row["state"] for row in rows)) if rows else None
    )
    _equal(data["attempts"], sum(row["attempt"] for row in rows) if rows else None)
    _equal(
        data["retries"],
        sum(max(0, row["attempt"] - 1) for row in rows) if rows else None,
    )
    _verify_backlog(data.get("logical_backlog"))
    _verify_latencies(data)
    for node in data["node_resources"]:
        _verify_node(node)
    return {
        "task_rows": len(rows),
        "output_rates_per_second": _output_rates(data["samples"]),
        "verified": True,
    }


def _scope_id(value: object) -> str:
    if not isinstance(value, str) or len(value) != 32 or UUID(value).hex != value:
        raise ValueError("Invalid provenance identity")
    return value


def _timestamp(value: object) -> None:
    if (
        isinstance(value, bool)
        or not isinstance(value, (int, float))
        or not 0 <= value < 2**53
    ):
        raise ValueError("Invalid provenance timestamp")


def _verify_source(value: object, expected_kind: str | None) -> None:
    if not isinstance(value, dict):
        raise TypeError("Invalid evidence source")
    source = cast("dict[str, object]", value)
    kind, status, freshness = (
        source.get(name) for name in ("kind", "status", "freshness")
    )
    if expected_kind is not None and kind != expected_kind:
        raise ValueError("Invalid evidence source kind")
    if status not in ("available", "unavailable", "indeterminate"):
        raise ValueError("Invalid evidence source status")
    if kind == "runtime":
        allowed = ("fresh", "stale") if status == "available" else ("unknown",)
    elif kind in ("configuration", "historical"):
        allowed = ("not_applicable",)
    else:
        raise ValueError("Invalid evidence source kind")
    if freshness not in allowed or not isinstance(source.get("authority"), str):
        raise ValueError("Invalid evidence source freshness or authority")
    observed = source["observed_at_unix_seconds"]
    if observed is not None or (kind != "configuration" and status == "available"):
        _timestamp(observed)
    if status == "available" and not isinstance(source.get("coverage"), str):
        raise ValueError("Missing observation coverage")


def provenance_scope(value: object) -> tuple[str | None, str, str]:
    """Read a saved identity after validating the versioned source envelope."""
    if not isinstance(value, dict):
        raise TypeError("Missing or malformed evidence provenance")
    data = cast("dict[str, object]", value)
    version = data.get("schema_version")
    if not isinstance(version, int) or isinstance(version, bool) or version != 1:
        raise ValueError("Unsupported evidence provenance version")
    profile = data.get("profile")
    if not isinstance(profile, str) or profile not in ("batch", "stream"):
        raise ValueError("Invalid evidence profile")
    _timestamp(data.get("captured_at_unix_seconds"))
    raw_sources = data.get("sources")
    if not isinstance(raw_sources, dict):
        raise TypeError("Missing evidence sources")
    sources = cast("dict[str, object]", raw_sources)
    if not _SOURCE_KINDS.keys() <= sources.keys():
        raise ValueError("Missing evidence sources")
    for name, source in sources.items():
        _verify_source(source, _SOURCE_KINDS.get(name))
    deployment = data["deployment_id"]
    return (
        None if deployment is None else _scope_id(deployment),
        profile,
        _scope_id(data.get("observer_scope")),
    )


def _verify_scope(evidence: Evidence, reference: Path | None) -> None:
    if "provenance" not in evidence and reference is None:
        return
    deployment, profile, observer = provenance_scope(evidence.get("provenance"))
    _equal((profile, observer), (evidence.get("mode"), evidence["clock_scope"]))
    if reference is not None:
        with reference.open("rb") as stream:
            raw = stream.read(262145)
        if len(raw) > 262144:
            raise ValueError("Diagnostics reference exceeds its byte limit")
        if deployment is None or provenance_scope(json.loads(raw)) != (
            deployment,
            profile,
            observer,
        ):
            raise ValueError(
                "Evidence scope does not match the supplied diagnostics reference"
            )


def main() -> None:
    """Print a reproducible verification result for one evidence export."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("evidence", type=Path)
    parser.add_argument(
        "--reference", type=Path, help="compare identity with saved diagnostics"
    )
    args = parser.parse_args()
    try:
        with args.evidence.open(encoding="utf-8-sig") as evidence:
            parsed: object = json.load(evidence)
        if not isinstance(parsed, dict):
            raise TypeError("Evidence must be a JSON object")
        raw = cast("Evidence", parsed)
        _verify_scope(raw, args.reference)
        result = recompute(raw)
    except (KeyError, OSError, TypeError, ValueError) as error:
        parser.error(str(error))
    sys.stdout.write(json.dumps(result, indent=2) + "\n")


if __name__ == "__main__":
    main()
