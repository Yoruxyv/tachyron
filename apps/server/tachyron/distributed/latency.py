# Copyright (c) 2026 Hans Valerie
"""Clock-scoped raw latency intervals and nearest-rank summaries."""

from collections.abc import Iterable
from dataclasses import dataclass
from math import ceil

KINDS = (
    "release_to_first_claim",
    "retry_ready_to_claim",
    "api_offer_to_puback",
    "api_offer_to_confirmed_terminal",
    "api_batch_start_to_finished",
)


@dataclass(frozen=True, slots=True)
class Interval:
    """One measured or censored interval in the observer's monotonic scope."""

    kind: str
    clock_scope: str
    started_seconds: float | None
    ended_seconds: float | None
    reason: str | None = None


def _distribution(rows: list[Interval]) -> dict[str, object]:
    values = sorted(
        row.ended_seconds - row.started_seconds
        for row in rows
        if row.started_seconds is not None
        and row.ended_seconds is not None
        and row.ended_seconds >= row.started_seconds
    )
    return {
        "unit": "seconds",
        "observations": len(rows),
        "samples": len(values),
        "censored": len(rows) - len(values),
        "p50": values[ceil(0.5 * len(values)) - 1] if values else None,
        "p95": values[ceil(0.95 * len(values)) - 1] if len(values) >= 20 else None,
        "p99": values[ceil(0.99 * len(values)) - 1] if len(values) >= 100 else None,
    }


def distributions(rows: Iterable[Interval], scope: str) -> dict[str, dict[str, object]]:
    """Summarize the raw bounded window, without combining clock scopes."""
    grouped: dict[str, list[Interval]] = {kind: [] for kind in KINDS}
    for row in rows:
        if row.clock_scope == scope:
            grouped[row.kind].append(row)
    return {kind: _distribution(samples) for kind, samples in grouped.items()}
