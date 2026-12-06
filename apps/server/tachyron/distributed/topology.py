# Copyright (c) 2026 Hans Valerie
"""Project operator-captured container observations onto the current preview."""

from collections import Counter
from hashlib import sha256
from pathlib import Path
from time import time
from typing import TYPE_CHECKING, Annotated, Literal, cast

from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator

from tachyron.distributed.resources import Cgroup
from tachyron.processing.dataset import read_input
from tachyron.processing.models import ProcessingError, ResourceLimits

if TYPE_CHECKING:
    from tachyron.distributed.observations import TaskObservation, WorkerObservation

_ROOT = Path("/run/tachyron-topology")
_LIMIT = ResourceLimits(max_file_bytes=32768)
_FRESH_SECONDS = 30
_Clock = Annotated[str, Field(pattern=r"^[0-9a-f]{32}$")]
_Role = Annotated[str, Field(pattern=r"^[a-z][a-z0-9-]{0,31}$")]
_Network = Literal["storage", "workers", "ingress", "dashboard-api", "default"]
_TopologyStatus = Literal["observed", "stale", "unavailable", "conflicting"]


class Lifetime(BaseModel):
    """PID 1 origin read from the inspected container itself."""

    model_config = ConfigDict(extra="forbid", strict=True)
    boot: Annotated[str, Field(pattern=r"^[0-9a-f-]{36}$")]
    start_ticks: int = Field(ge=1)


class ContainerObservation(BaseModel):
    """An allowlisted point-in-time projection of one Docker container."""

    model_config = ConfigDict(extra="forbid", strict=True)
    container_id: Annotated[str, Field(pattern=r"^[0-9a-f]{64}$")]
    started_at: Annotated[str, Field(pattern=r"^[0-9TZ:.+-]{1,40}$")]
    state: Literal[
        "created", "running", "paused", "restarting", "removing", "exited", "dead"
    ]
    health: Literal["starting", "healthy", "unhealthy"] | None = None
    networks: list[_Network] = Field(max_length=5)
    cpu_limit_cores: float | None = Field(default=None, gt=0, allow_inf_nan=False)
    memory_limit_bytes: int | None = Field(default=None, gt=0, lt=2**53)
    lifetime: Lifetime | None = None
    worker_incarnation: _Clock | None = None
    change: Literal["restarted", "replaced"] | None = None


class DockerSnapshot(BaseModel):
    """Contents of the bounded operator-owned snapshot file."""

    model_config = ConfigDict(extra="forbid", strict=True)
    version: Literal[1]
    project: Annotated[str, Field(pattern=r"^[a-z0-9][a-z0-9_-]{0,62}$")]
    profile: Literal["batch", "stream"]
    deployment_id: _Clock
    observer_scope: _Clock
    captured_at: float = Field(gt=0, allow_inf_nan=False)
    services: dict[
        _Role, Annotated[list[ContainerObservation], Field(max_length=2)]
    ] = Field(max_length=16)

    @model_validator(mode="after")
    def unique_containers(self) -> "DockerSnapshot":
        """Refuse contradictory assignments of the same container identity."""
        identities = [
            row.container_id for group in self.services.values() for row in group
        ]
        if len(set(identities)) != len(identities):
            raise ValueError("Container appears under multiple observations")
        return self


def _read_snapshot(root: Path) -> tuple[DockerSnapshot | None, str | None]:
    try:
        raw = read_input(root, "snapshot.json", _LIMIT)
    except FileNotFoundError:
        return None, None
    return DockerSnapshot.model_validate_json(raw), sha256(raw).hexdigest()


def _snapshot_status(
    data: DockerSnapshot | None,
    project: str,
    profile: str,
    deployment: str | None,
    observer: str,
    evaluated_at: float,
) -> _TopologyStatus:
    if data is None or deployment is None:
        return "unavailable"
    if (data.project, data.profile, data.deployment_id, data.observer_scope) != (
        project,
        profile,
        deployment,
        observer,
    ):
        return "conflicting"
    age = evaluated_at - data.captured_at
    if age < -2:
        return "conflicting"
    return "observed" if age < _FRESH_SECONDS else "stale"


def _visible_service(
    entries: list[ContainerObservation], status: _TopologyStatus
) -> dict[str, object]:
    if len(entries) > 1:
        return {"status": "conflicting", "container": None}
    if not entries:
        return {
            "status": "missing" if status == "observed" else status,
            "container": None,
        }
    return {
        "status": status,
        "container": entries[0].model_dump(exclude={"lifetime", "worker_incarnation"}),
    }


def _bind_resource(
    row: dict[str, object],
    containers: list[ContainerObservation],
    status: _TopologyStatus,
) -> dict[str, object]:
    if status != "observed" or len(containers) != 1:
        return {"node": row["node"], "status": "lifetime unavailable"}
    container = containers[0]
    stamp, sample = container.lifetime, row.get("current")
    if container.state != "running" or stamp is None or not isinstance(sample, Cgroup):
        return {"node": row["node"], "status": "lifetime unavailable"}
    if (sample.boot, sample.start_ticks, sample.container) != (
        stamp.boot,
        stamp.start_ticks,
        container.container_id[:12],
    ):
        return {"node": row["node"], "status": "lifetime mismatch"}
    return {
        name: value
        for name, value in row.items()
        if name not in ("current", "previous")
    }


def _session_match(
    worker: "WorkerObservation",
    entries: list[ContainerObservation],
    sample: dict[str, object],
) -> str:
    if (
        len(entries) != 1
        or entries[0].state != "running"
        or "workers" not in entries[0].networks
    ):
        return "unavailable"
    age, contact = sample.get("ledger_age_seconds"), worker.last_contact_age_seconds
    if (
        sample["state"] != "running"
        or sample["ledger_status"] != "observed"
        or not isinstance(age, (int, float))
        or contact is None
        or age + contact >= 12
    ):
        return "unavailable"
    incarnation = entries[0].worker_incarnation
    if incarnation is None or worker.incarnation is None:
        return "unavailable"
    return "matched" if incarnation == worker.incarnation else "conflicting"


def topology_view(
    project: str,
    deployment: str | None,
    sample: dict[str, object],
    nodes: list[dict[str, object]],
    storage: tuple[str, ...],
    *,
    root: Path = _ROOT,
) -> dict[str, object]:
    """Read the fixed projection and bind it to this summary's observer and samples."""
    profile, observer = str(sample["mode"]), str(sample["clock_scope"])
    roles = (
        (*storage, "coordinator", "worker1", "worker2", "dashboard")
        if profile == "batch"
        else (
            *storage,
            "broker",
            "consumer",
            "stream-init",
            "worker1",
            "worker2",
            "dashboard",
        )
    )
    try:
        snapshot, digest = _read_snapshot(root)
    except OSError:
        snapshot, digest, status = None, None, "unavailable"
        evaluated_at = time()
    except (ProcessingError, ValidationError):
        snapshot, digest, status = None, None, "conflicting"
        evaluated_at = time()
    else:
        evaluated_at = time()
        status = _snapshot_status(
            snapshot, project, profile, deployment, observer, evaluated_at
        )
    visible = snapshot if status in ("observed", "stale") else None
    services = {} if visible is None else visible.services
    workers = cast("tuple[WorkerObservation, ...]", sample["workers"])
    rows = cast("list[TaskObservation]", sample["rows"])
    successes = Counter(row.worker for row in rows if row.state == "succeeded")
    return {
        "version": 1,
        "source": "docker_inspect",
        "deployment_id": deployment,
        "observer_scope": observer,
        "project": project,
        "status": status,
        "evaluated_at": evaluated_at,
        "captured_at": None if visible is None else visible.captured_at,
        "snapshot_sha256": None if visible is None else digest,
        "services": [
            {"role": role, **_visible_service(services.get(role, []), status)}
            for role in roles
        ],
        "participation": [
            {
                "worker": worker.identity,
                "matching_service": _session_match(
                    worker, services.get(worker.identity, []), sample
                )
                if status == "observed"
                else "unavailable",
                "successful_rows": successes[worker.identity],
            }
            for worker in workers
        ],
        "resources": [
            _bind_resource(row, services.get(str(row["node"]), []), status)
            for row in nodes
        ],
    }
