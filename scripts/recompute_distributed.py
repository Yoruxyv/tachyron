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


def main() -> None:
    """Print a reproducible verification result for one evidence export."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("evidence", type=Path)
    args = parser.parse_args()
    with args.evidence.open(encoding="utf-8-sig") as evidence:
        raw = cast("Evidence", json.load(evidence))
        sys.stdout.write(json.dumps(recompute(raw), indent=2) + "\n")


if __name__ == "__main__":
    main()
