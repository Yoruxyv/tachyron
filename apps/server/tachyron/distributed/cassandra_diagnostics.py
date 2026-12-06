# Copyright (c) 2026 Hans Valerie
"""Bounded projections of operator-captured Cassandra evidence."""

from functools import lru_cache
from hashlib import sha256
from pathlib import Path
from time import time
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from tachyron.distributed.cassandra_ring import check_capture
from tachyron.processing.dataset import read_input
from tachyron.processing.models import ProcessingError, ResourceLimits

_ROOT = Path("/run/tachyron-topology")
_LIMIT = ResourceLimits(max_file_bytes=65536)
_Id = Annotated[str, Field(pattern=r"^[0-9a-f]{32}$")]
_Digest = Annotated[str, Field(pattern=r"^[0-9a-f]{64}$")]
_Label = Annotated[str, Field(pattern=r"^[a-zA-Z0-9_.-]{1,64}$")]
_Token = Annotated[str, Field(pattern=r"^-?(0|[1-9][0-9]{0,18})$")]
_Timestamp = Annotated[float, Field(gt=0, allow_inf_nan=False)]
_Status = Literal["observed", "stale", "partial", "unavailable", "indeterminate"]


class _Record(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class Member(_Record):
    """VNode ownership and membership from a named Cassandra observer."""

    host_id: _Id
    service: Literal["db1", "db2", "db3", "db4"]
    endpoint: Annotated[str, Field(pattern=r"^[0-9.]{7,15}$")]
    dc: _Label
    rack: _Label
    schema_version: _Id
    status: Literal["UN", "DN", "UJ", "UL", "UM", "DJ", "DL", "DM"]
    tokens: list[_Token] = Field(min_length=1, max_length=256)


class Placement(_Record):
    """A typed task key with matching driver and Cassandra observations."""

    workload: _Id
    ordinal: int = Field(ge=0, lt=1000)
    shard: int = Field(ge=0, lt=16)
    routing_key_hex: Annotated[str, Field(pattern=r"^[0-9a-f]{84}$")]
    token: _Token
    cql_token: _Token
    replicas: list[_Id] = Field(min_length=3, max_length=3)
    nodetool_replicas: list[_Id] = Field(min_length=3, max_length=3)


class Capture(_Record):
    """The bounded snapshot published after before/after observations agree."""

    version: Literal[1]
    project: _Label
    profile: Literal["batch", "stream"]
    deployment_id: _Id
    observer_scope: _Id
    started_at: _Timestamp
    captured_at: _Timestamp
    driver_version: Literal["3.30.1"]
    cassandra_version: Literal["5.0.9"]
    partitioner: Literal["org.apache.cassandra.dht.Murmur3Partitioner"]
    replication: dict[_Label, str] = Field(max_length=4)
    ring_id: _Digest
    post_ring_id: _Digest
    query_host: _Id
    members: list[Member] = Field(min_length=1, max_length=4)
    requested_partitions: int = Field(ge=0, le=8)
    placements: list[Placement] = Field(max_length=8)


class Trial(_Record):
    """An operator-recorded exact-key outcome under a controlled fault."""

    phase: Literal["replica_down", "majority", "minority", "reply_lost", "healed"]
    workload: _Id
    shard: int = Field(ge=0, lt=16)
    replicas: list[_Id] = Field(min_length=3, max_length=3)
    reachable: list[_Id] | None = Field(max_length=3)
    outcome: Literal[
        "applied", "unavailable", "timeout", "indeterminate", "serial_match"
    ]
    row_digest: _Digest | None
    intended_digest: _Digest | None = None


class HistoricalExperiment(_Record):
    """Dated operator evidence with per-key scope and raw artifact references."""

    name: _Label
    captured_at: _Timestamp
    ring_id: _Digest
    placement_artifact: _Label
    artifacts: dict[_Label, _Digest] = Field(min_length=1, max_length=12)
    trials: list[Trial] = Field(min_length=1, max_length=40)


class History(_Record):
    """Historical experiments stay separate from the active deployment scope."""

    version: Literal[1]
    experiments: list[HistoricalExperiment] = Field(max_length=4)


def capture_status(capture: Capture, now: float) -> _Status:
    """Withhold placement if the operator could not establish a stable ring."""
    if (
        capture.ring_id != capture.post_ring_id
        or not 0 <= capture.captured_at - capture.started_at <= 120
        or capture.captured_at > now + 2
    ):
        return "indeterminate"
    if now - capture.captured_at > 60:
        return "stale"
    if len(capture.placements) < capture.requested_partitions:
        return "partial"
    return "observed"


def _operator_file(root: Path, name: str) -> bytes | None:
    try:
        return read_input(root, name, _LIMIT)
    except (OSError, ProcessingError):
        return None


def _history(root: Path) -> list[HistoricalExperiment]:
    raw = _operator_file(root, "cassandra-history.json")
    if raw is None:
        return []
    try:
        return History.model_validate_json(raw).experiments
    except ValidationError:
        return []


@lru_cache(maxsize=4)
def _validated_capture(raw: bytes) -> Capture | None:
    """Check bounded immutable file contents once per cached capture."""
    try:
        capture = Capture.model_validate_json(raw)
        check_capture(capture.model_dump(mode="json"))
    except ValueError:
        return None
    return capture


def _scoped_capture(
    raw: bytes, project: str, profile: object, deployment: object, scope: object
) -> Capture | None:
    capture = _validated_capture(raw)
    if capture is None:
        return None
    if (
        capture.project,
        capture.profile,
        capture.deployment_id,
        capture.observer_scope,
    ) != (
        project,
        profile,
        deployment,
        scope,
    ):
        return None
    return capture


def cassandra_view(
    project: str,
    deployment: str | None,
    summary: dict[str, object],
    *,
    root: Path = _ROOT,
) -> dict[str, object]:
    """Read operator files only, preserving the authenticated preview scope."""
    now = time()
    scope = summary["clock_scope"]
    raw = _operator_file(root, "cassandra.json")
    capture = (
        None
        if raw is None
        else _scoped_capture(raw, project, summary["mode"], deployment, scope)
    )
    status: _Status = "unavailable" if raw is None else "indeterminate"
    if capture is not None:
        status = capture_status(capture, now)
    return {
        "version": 1,
        "deployment_id": deployment,
        "observer_scope": scope,
        "project": project,
        "status": status,
        "evaluated_at": now,
        "configured": {
            "dc": "datacenter1",
            "rf": 3,
            "serial": "LOCAL_SERIAL",
            "commit": "LOCAL_QUORUM",
        },
        "capture_sha256": sha256(raw).hexdigest() if raw is not None else None,
        "capture": capture if status in ("observed", "partial", "stale") else None,
        "history": _history(root),
    }
