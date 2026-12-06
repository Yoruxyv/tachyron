# Copyright (c) 2026 Hans Valerie
"""Check saved topology projections against D5 rows and collector captures."""

import json
from collections import Counter
from collections.abc import Mapping
from hashlib import sha256
from pathlib import Path
from typing import cast

_LIMIT = 32768
_CONTAINER_FIELDS = (
    "container_id",
    "started_at",
    "state",
    "health",
    "networks",
    "cpu_limit_cores",
    "memory_limit_bytes",
    "change",
)
_RESOURCE_FIELDS = (
    "cpu_core_percent",
    "memory_bytes",
    "cpu_limit_cores",
    "memory_limit_bytes",
)


def _object(value: object) -> dict[str, object]:
    if not isinstance(value, dict):
        raise TypeError("Expected a topology evidence object")
    return cast("dict[str, object]", value)


def _rows(value: object) -> list[dict[str, object]]:
    if not isinstance(value, list):
        raise TypeError("Expected topology evidence rows")
    return [_object(item) for item in cast("list[object]", value)]


def _check(actual: object, expected: object, claim: str) -> None:
    if actual != expected:
        raise ValueError(f"Topology evidence mismatch: {claim}")


def _index(value: object, key: str) -> dict[str, dict[str, object]]:
    rows = _rows(value)
    index = {str(row[key]): row for row in rows}
    _check(len(index), len(rows), f"unique {key}")
    return index


def _clock(value: object) -> float:
    if (
        isinstance(value, bool)
        or not isinstance(value, (int, float))
        or not 0 <= value < 2**53
    ):
        raise ValueError("Invalid topology evidence timestamp")
    return value


def _read_reference(
    path: Path, view: Mapping[str, object], profile: object
) -> dict[str, object]:
    with path.open("rb") as stream:
        payload = stream.read(_LIMIT + 1)
    if len(payload) > _LIMIT:
        raise ValueError("Topology snapshot exceeds its byte limit")
    digest = view.get("snapshot_sha256")
    if digest is not None:
        _check(sha256(payload).hexdigest(), digest, "snapshot digest")
    capture = _object(json.loads(payload))
    _check(capture.get("version"), 1, "snapshot version")
    _check(capture.get("profile"), profile, "snapshot profile")
    for field in ("project", "deployment_id", "observer_scope", "captured_at"):
        _check(capture.get(field), view[field], f"snapshot {field}")
    services = _object(capture["services"])
    groups = [_rows(group) for group in services.values()]
    if len(groups) > 16 or any(len(group) > 2 for group in groups):
        raise ValueError("Topology snapshot exceeds its service limits")
    identities = [row["container_id"] for group in groups for row in group]
    _check(len(set(identities)), len(identities), "unique container identities")
    return services


def _sole_container(
    services: Mapping[str, object], role: str
) -> dict[str, object] | None:
    entries = _rows(services.get(role, []))
    return entries[0] if len(entries) == 1 else None


def _service_projection(
    entries: list[dict[str, object]], status: object
) -> tuple[object, dict[str, object] | None]:
    if len(entries) > 1:
        return "conflicting", None
    if not entries:
        return "missing" if status == "observed" else "stale", None
    return status, {key: entries[0].get(key) for key in _CONTAINER_FIELDS}


def _check_services(view: Mapping[str, object], capture: Mapping[str, object]) -> None:
    for role, service in _index(view["services"], "role").items():
        _check(
            (service["status"], service["container"]),
            _service_projection(_rows(capture.get(role, [])), view["status"]),
            f"service {role}",
        )


def _session_link(
    data: Mapping[str, object],
    capture: Mapping[str, object],
    worker: Mapping[str, object],
) -> str:
    container = _sole_container(capture, str(worker["identity"]))
    if container is None or container["state"] != "running":
        return "unavailable"
    if "workers" not in cast("list[str]", container["networks"]):
        return "unavailable"
    if data["state"] != "running" or data["ledger_status"] != "observed":
        return "unavailable"
    age, contact = data["ledger_age_seconds"], worker["last_contact_age_seconds"]
    if age is None or contact is None or _clock(age) + _clock(contact) >= 12:
        return "unavailable"
    marker, incarnation = container.get("worker_incarnation"), worker["incarnation"]
    if marker is None or incarnation is None:
        return "unavailable"
    return "matched" if marker == incarnation else "conflicting"


def _check_workers(
    data: Mapping[str, object],
    view: Mapping[str, object],
    capture: Mapping[str, object] | None,
) -> None:
    workers = _index(data["workers"], "identity")
    projected = _index(view["participation"], "worker")
    _check(projected.keys(), workers.keys(), "worker roster")
    successes = Counter(
        row["worker"] for row in _rows(data["rows"]) if row["state"] == "succeeded"
    )
    for identity, row in projected.items():
        _check(
            row["successful_rows"],
            successes[identity],
            f"worker {identity} successful rows",
        )
        if view["status"] != "observed":
            _check(
                row["matching_service"], "unavailable", f"withheld worker {identity}"
            )
        elif capture is not None:
            _check(
                row["matching_service"],
                _session_link(data, capture, workers[identity]),
                f"worker {identity} session link",
            )


def _lifetime_status(
    raw: Mapping[str, object], container: dict[str, object] | None
) -> str:
    if container is None or container["state"] != "running":
        return "lifetime unavailable"
    stamp, current = container.get("lifetime"), raw.get("current")
    if stamp is None or current is None:
        return "lifetime unavailable"
    observed, sample = _object(stamp), _object(current)
    lifetime = (
        observed["boot"],
        observed["start_ticks"],
        str(container["container_id"])[:12],
    )
    if lifetime != (sample["boot"], sample["start_ticks"], sample.get("container")):
        return "lifetime mismatch"
    return str(raw["status"])


def _verify_resource_reading(
    raw: Mapping[str, object], row: Mapping[str, object], role: str
) -> None:
    _check(
        dict(row),
        {
            name: value
            for name, value in raw.items()
            if name not in ("current", "previous")
        },
        f"resource {role} projection",
    )
    current = _object(raw["current"])
    age = raw["age_seconds"]
    fresh = age is not None and _clock(age) <= 35
    _check(
        row["status"], "observed" if fresh else "stale", f"resource {role} freshness"
    )
    _check(
        row["memory_bytes"],
        current["memory_bytes"] if fresh else None,
        f"resource {role} memory",
    )
    _check(
        row["memory_limit_bytes"],
        current["memory_limit_bytes"],
        f"resource {role} memory limit",
    )
    quota = current["quota_us"]
    period = _clock(current["period_us"])
    if period == 0:
        raise ValueError("Invalid cgroup CPU period")
    cpu_limit = None if quota is None else _clock(quota) / period
    _check(row["cpu_limit_cores"], cpu_limit, f"resource {role} CPU limit")
    if not fresh:
        _check(row["cpu_core_percent"], None, f"resource {role} stale CPU")


def _check_resources(
    data: Mapping[str, object],
    view: Mapping[str, object],
    capture: Mapping[str, object] | None,
) -> None:
    nodes = _index(data["node_resources"], "node")
    projected = _index(view["resources"], "node")
    _check(projected.keys(), nodes.keys(), "resource roster")
    for role, row in projected.items():
        status = row["status"]
        if view["status"] != "observed":
            _check(status, "lifetime unavailable", f"withheld resource {role}")
        elif capture is not None:
            _check(
                status,
                _lifetime_status(nodes[role], _sole_container(capture, role)),
                f"resource {role} lifetime",
            )
        if status in ("lifetime unavailable", "lifetime mismatch"):
            _check(
                {key: row.get(key) for key in _RESOURCE_FIELDS},
                dict.fromkeys(_RESOURCE_FIELDS),
                f"withheld resource {role} values",
            )
        else:
            _verify_resource_reading(nodes[role], row, role)


def verify_topology(
    data: Mapping[str, object], reference: Path | None
) -> dict[str, str] | None:
    """Check corroboration at capture time and report which claims were checked."""
    if "topology" not in data and reference is None:
        return None
    view = _object(data.get("topology"))
    provenance = _object(data.get("provenance"))
    _check(
        (view["version"], view["source"]), (1, "docker_inspect"), "format and authority"
    )
    _check(view["observer_scope"], data["clock_scope"], "observer scope")
    _check(view["deployment_id"], provenance["deployment_id"], "deployment scope")
    _check_roster(data, view)
    status = view["status"]
    if status not in ("observed", "stale", "unavailable", "conflicting"):
        raise ValueError("Invalid topology evidence status")
    visible = status in ("observed", "stale")
    if visible and view["deployment_id"] is None:
        raise ValueError("Visible topology requires a deployment identity")
    freshness = _check_window(view, visible)
    capture = _match_reference(data, view, reference, visible)
    _check_workers(data, view, capture)
    _check_resources(data, view, capture)
    return {
        "scope_and_counts": "checked",
        "freshness": freshness,
        "operator_snapshot": _reference_status(capture, visible),
        "snapshot_digest": _digest_status(view, capture),
    }


def _check_roster(data: Mapping[str, object], view: Mapping[str, object]) -> None:
    roles = _index(data["node_resources"], "node").keys() | {
        "worker1",
        "worker2",
        "dashboard",
    }
    if data["mode"] == "batch":
        roles.add("coordinator")
    else:
        roles.update(("broker", "consumer", "stream-init"))
    _check(_index(view["services"], "role").keys(), roles, "configured service roster")


def _check_window(view: Mapping[str, object], visible: bool) -> str:
    if not visible:
        _check(view["captured_at"], None, "withheld capture timestamp")
        _check(view.get("snapshot_sha256"), None, "withheld capture digest")
        for row in _rows(view["services"]):
            _check(
                (row["status"], row["container"]),
                (view["status"], None),
                "withheld service",
            )
        return "withheld"
    captured = _clock(view["captured_at"])
    if "evaluated_at" not in view:
        return "not_recorded"
    age = _clock(view["evaluated_at"]) - captured
    if age < -2:
        raise ValueError("Topology snapshot is ahead of its evaluation clock")
    _check(view["status"], "observed" if age < 30 else "stale", "capture freshness")
    return "checked"


def _match_reference(
    data: Mapping[str, object],
    view: Mapping[str, object],
    reference: Path | None,
    visible: bool,
) -> dict[str, object] | None:
    if reference is None:
        return None
    if not visible:
        raise ValueError("This export has no visible topology snapshot to compare")
    capture = _read_reference(reference, view, data["mode"])
    _check_services(view, capture)
    return capture


def _reference_status(capture: Mapping[str, object] | None, visible: bool) -> str:
    if capture is not None:
        return "consistent"
    return "reference_required" if visible else "withheld"


def _digest_status(
    view: Mapping[str, object], capture: Mapping[str, object] | None
) -> str:
    if view.get("snapshot_sha256") is None:
        return "not_recorded"
    return "matched" if capture is not None else "not_checked"
