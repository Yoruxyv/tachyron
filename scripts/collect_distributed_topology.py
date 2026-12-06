# Copyright (c) 2026 Hans Valerie
"""Capture one bounded topology snapshot on the Docker operator host."""

import argparse
import json
import os
import re
import subprocess
import sys
from pathlib import Path
from tempfile import NamedTemporaryFile
from time import monotonic, process_time, time
from typing import TypedDict, cast

_ID = re.compile(r"[0-9a-f]{64}")
_CLOCK = re.compile(r"[0-9a-f]{32}")
_PROJECT = re.compile(r"[a-z0-9][a-z0-9_-]{0,62}")
_NETWORKS = ("storage", "workers", "ingress", "dashboard-api", "default")
_COMMON = ("db1", "db2", "db3", "db4", "worker1", "worker2", "dashboard")
_INSPECT = (
    '[{{json .Id}},{{json (index .Config.Labels "com.docker.compose.project")}},'
    '{{json (index .Config.Labels "com.docker.compose.service")}},'
    "{{json .State}},{{json .HostConfig.NanoCpus}},{{json .HostConfig.Memory}},"
    "{{json .NetworkSettings.Networks}}]"
)
_SCOPE = """
import json, os
from pathlib import Path
from urllib.request import Request, urlopen
token = Path('/run/operator-token').read_text().strip()
req = Request('http://127.0.0.1:8000/api/distributed/v1/diagnostics',
              headers={'Authorization': 'Bearer ' + token, 'X-Tachyron-Request': '1'})
with urlopen(req, timeout=2) as response:
    data = json.load(response)
print(json.dumps([os.environ['TACHYRON_TOPOLOGY_PROJECT'], data['profile'],
                  data['deployment_id'], data['observer_scope']]))
"""
_LIFETIME = """cat /proc/sys/kernel/random/boot_id
awk '{sub(/^.*\\) /, ""); print $20}' /proc/1/stat
hostname
"""


class Runtime(TypedDict):
    """Selected Docker engine state."""

    Status: str
    StartedAt: str
    Health: dict[str, str]


def _docker(deadline: float, *args: str) -> str:
    remaining = deadline - monotonic()
    if remaining <= 0:
        raise TimeoutError("Topology capture exceeded ten seconds")
    result = subprocess.run(  # noqa: S603 -- Fixed CLI operations and validated Docker identifiers.
        ["docker", *args],  # noqa: S607 -- Use the operator's configured Docker CLI.
        check=True,
        capture_output=True,
        encoding="utf-8",
        timeout=remaining,
    )
    return result.stdout


def _container(raw: str, project: str) -> tuple[str, dict[str, object]]:
    identifier, actual_project, role, state, cpu, ram, networks = cast(
        "tuple[str, str, str, Runtime, int, int, dict[str, object]]", json.loads(raw)
    )
    if project != actual_project or not _ID.fullmatch(identifier):
        raise ValueError("Unexpected Docker container scope")
    return role, {
        "container_id": identifier,
        "state": state["Status"],
        "started_at": state["StartedAt"],
        "health": (state.get("Health") or {}).get("Status"),
        "networks": [name for name in _NETWORKS if f"{project}_{name}" in networks],
        "cpu_limit_cores": cpu / 1e9 if cpu > 0 else None,
        "memory_limit_bytes": ram if ram > 0 else None,
    }


def _roster(
    deadline: float, project: str, allowed: tuple[str, ...]
) -> dict[str, list[dict[str, object]]]:
    identifiers = _docker(
        deadline,
        "ps",
        "-aq",
        "--no-trunc",
        "--filter",
        f"label=com.docker.compose.project={project}",
        "--filter",
        "label=com.docker.compose.oneoff=False",
    ).split()
    if (
        not identifiers
        or len(identifiers) > 20
        or not all(_ID.fullmatch(value) for value in identifiers)
    ):
        raise ValueError("No bounded Docker project roster was found")
    services: dict[str, list[dict[str, object]]] = {}
    for line in _docker(
        deadline,
        "inspect",
        "--type",
        "container",
        "--format",
        _INSPECT,
        *sorted(identifiers),
    ).splitlines():
        role, container = _container(line, project)
        if role in allowed:
            services.setdefault(role, []).append(container)
    return services


def _scope(
    deadline: float, group: list[dict[str, object]], project: str, profile: str
) -> tuple[str, str]:
    if len(group) != 1 or group[0]["state"] != "running":
        raise ValueError("The project has no single running distributed API container")
    output = _docker(
        deadline,
        "exec",
        str(group[0]["container_id"]),
        "/app/.venv/bin/python",
        "-c",
        _SCOPE,
    )
    source_project, mode, deployment, observer = cast(
        "tuple[str, str, str | None, str]", json.loads(output)
    )
    if (
        (source_project, mode) != (project, profile)
        or not deployment
        or not _CLOCK.fullmatch(deployment)
        or not _CLOCK.fullmatch(observer)
    ):
        raise ValueError(
            "The API container has an incompatible or unavailable deployment scope"
        )
    return deployment, observer


def _observe_lifetime(deadline: float, row: dict[str, object]) -> None:
    container = str(row["container_id"])
    boot, ticks, hostname = _docker(
        deadline, "exec", container, "sh", "-c", _LIFETIME
    ).split()
    start = int(ticks)
    if (
        hostname == container[:12]
        and re.fullmatch(r"[0-9a-f-]{36}", boot)
        and start > 0
    ):
        row["lifetime"] = {"boot": boot, "start_ticks": start}


def _observe_registration(deadline: float, role: str, row: dict[str, object]) -> None:
    identity, incarnation = _docker(
        deadline, "exec", str(row["container_id"]), "cat", "/scratch/.topology-worker"
    ).split()
    if identity == role and _CLOCK.fullmatch(incarnation):
        row["worker_incarnation"] = incarnation


def _observe_process(deadline: float, role: str, row: dict[str, object]) -> None:
    if row["state"] != "running":
        return
    try:
        if role in ("db1", "db2", "db3", "db4", "broker"):
            _observe_lifetime(deadline, row)
        elif role in ("worker1", "worker2"):
            _observe_registration(deadline, role, row)
    except (subprocess.CalledProcessError, ValueError):
        # The scoped Docker inspection is still usable without in-container evidence.
        return


def _capture(project: str, profile: str) -> dict[str, object]:
    started = time()
    deadline = monotonic() + 10
    api = "coordinator" if profile == "batch" else "consumer"
    roles = (
        (*_COMMON, api)
        if profile == "batch"
        else (*_COMMON, api, "broker", "stream-init")
    )
    services = _roster(deadline, project, roles)
    deployment, observer = _scope(deadline, services.get(api, []), project, profile)
    captured = {role: [row.copy() for row in group] for role, group in services.items()}
    for role, group in captured.items():
        if len(group) == 1:
            _observe_process(deadline, role, group[0])
    if services != _roster(deadline, project, roles):
        raise ValueError("Docker project changed while collecting process evidence")
    if (deployment, observer) != _scope(
        deadline, services.get(api, []), project, profile
    ):
        raise ValueError("API observer changed during topology capture")
    return {
        "version": 1,
        "project": project,
        "profile": profile,
        "deployment_id": deployment,
        "observer_scope": observer,
        "captured_at": started,
        "services": {role: group[:2] for role, group in captured.items()},
    }


def _record_changes(snapshot: dict[str, object], path: Path) -> None:
    try:
        with path.open("rb") as stream:
            old = cast("dict[str, object]", json.loads(stream.read(32768)))
        scope = ("project", "profile", "deployment_id", "observer_scope")
        if any(old.get(key) != snapshot[key] for key in scope):
            return
        previous = cast("dict[str, list[dict[str, object]]]", old["services"])
        current = cast("dict[str, list[dict[str, object]]]", snapshot["services"])
        for role, group in current.items():
            prior = previous.get(role, [])
            if len(prior) != 1 or len(group) != 1:
                continue
            row, last = group[0], prior[0]
            if row["container_id"] != last["container_id"]:
                row["change"] = "replaced"
            elif row["started_at"] != last["started_at"]:
                row["change"] = "restarted"
    except (OSError, AttributeError, KeyError, TypeError, ValueError):
        return


def _publish(snapshot: dict[str, object], directory: Path) -> None:
    target = directory / "snapshot.json"
    _record_changes(snapshot, target)
    payload = json.dumps(snapshot, separators=(",", ":")).encode("utf-8")
    if len(payload) > 32768:
        raise ValueError("Topology snapshot exceeds its byte limit")
    temporary = None
    try:
        with NamedTemporaryFile(
            dir=directory, prefix=".snapshot-", delete=False
        ) as stream:
            temporary = Path(stream.name)
            stream.write(payload)
            stream.flush()
            os.fsync(stream.fileno())
        temporary.chmod(0o644)
        temporary.replace(target)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


def main() -> None:
    """Validate the requested namespace and write one snapshot atomically."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--project", required=True)
    parser.add_argument("--profile", choices=("batch", "stream"), required=True)
    parser.add_argument("--directory", type=Path, required=True)
    args = parser.parse_args()
    if not _PROJECT.fullmatch(args.project) or not args.directory.is_dir():
        parser.error(
            "Specify an owned Compose project and an existing snapshot directory"
        )
    started, cpu = monotonic(), process_time()
    try:
        _publish(_capture(args.project, args.profile), args.directory)
    except (OSError, ValueError, subprocess.SubprocessError) as error:
        parser.error(f"Topology capture failed: {type(error).__name__}: {error}")
    sys.stdout.write(
        json.dumps(
            {
                "elapsed_seconds": monotonic() - started,
                "collector_cpu_seconds": process_time() - cpu,
            }
        )
        + "\n"
    )


if __name__ == "__main__":
    main()
