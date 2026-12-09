# Copyright (c) 2026 Hans Valerie
"""Identity and source metadata for the bounded distributed evidence window."""

from dataclasses import dataclass
from pathlib import Path
from typing import Literal
from uuid import UUID, uuid4

from tachyron.processing.dataset import read_input
from tachyron.processing.models import ResourceLimits
from tachyron.remote.storage import durable_write, own_directory

_MARKER_LIMIT = ResourceLimits(max_file_bytes=33)


def _read_id(marker: Path) -> str:
    raw = read_input(marker.parent, marker.name, _MARKER_LIMIT)
    value = UUID(raw.removesuffix(b"\n").decode("ascii"))
    if raw != f"{value.hex}\n".encode("ascii"):
        raise ValueError("Invalid deployment identity marker")
    return value.hex


def read_deployment_identity(
    state: Path, profile: Literal["batch", "stream"]
) -> str | None:
    """Read a verified live identity without creating a marker."""
    try:
        return _read_id(state / f".evidence-{profile}-v1")
    except (OSError, ValueError):
        return None


def deployment_identity(state: Path, profile: Literal["batch", "stream"]) -> str | None:
    """Retain one deployment ID across restarts of the private state volume."""
    name = f".evidence-{profile}-v1"
    try:
        return _read_id(state / name)
    except FileNotFoundError:
        pass
    except (OSError, ValueError):
        return None
    try:
        with own_directory(state) as root:
            marker = root / name
            try:
                return _read_id(marker)
            except FileNotFoundError:
                identity = uuid4().hex
                durable_write(marker, f"{identity}\n".encode("ascii"))
                return identity
    except (OSError, ValueError):
        return None


@dataclass(frozen=True, slots=True)
class Source:
    """An observation's authority, time, coverage and availability."""

    kind: Literal["configuration", "runtime", "historical"]
    authority: str
    status: Literal["available", "unavailable", "indeterminate"]
    freshness: Literal["fresh", "stale", "unknown", "not_applicable"]
    observed_at_unix_seconds: float | None
    coverage: str | None
    reason: str | None = None


def runtime_source(
    authority: str,
    status: str,
    observed_at: float | None,
    coverage: str,
    deployment: str | None,
) -> Source:
    """Translate D5 source status while requiring a bound deployment."""
    if deployment is None:
        return Source(
            "runtime",
            authority,
            "unavailable",
            "unknown",
            None,
            None,
            "deployment_identity_unavailable",
        )
    if status == "indeterminate":
        return Source(
            "runtime",
            authority,
            "indeterminate",
            "unknown",
            observed_at,
            None,
            "unconfirmed_read",
        )
    if observed_at is None or status == "unavailable":
        return Source(
            "runtime",
            authority,
            "unavailable",
            "unknown",
            None,
            None,
            "observation_missing",
        )
    return Source(
        "runtime",
        authority,
        "available",
        "stale" if status == "stale" else "fresh",
        observed_at,
        coverage,
    )
