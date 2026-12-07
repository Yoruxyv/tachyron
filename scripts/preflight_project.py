# Copyright (c) 2026 Hans Valerie
"""Read-only Compose namespace and local publication checks."""

import errno
import json
import os
import re
import socket
from collections.abc import Callable
from pathlib import Path
from typing import Any, Literal

_CONTAINER = (
    '[{{json .ID}},{{json .Names}},{{json (.Label "com.docker.compose.project")}}]'
)
_INSPECT = (
    '[{{json .Id}},{{json (index .Config.Labels "com.docker.compose.project")}},'
    '{{json (index .Config.Labels "com.docker.compose.project.working_dir")}},'
    '{{json (index .Config.Labels "com.docker.compose.project.config_files")}},'
    '{{json (index .Config.Labels "com.docker.compose.service")}},'
    '{{json (index .Config.Labels "com.docker.compose.oneoff")}},'
    '{{json .State.Running}},{{json (index .NetworkSettings.Ports "8080/tcp")}}]'
)
_ID = re.compile(r"[0-9a-f]{64}")
_PORT = 8000


def rows(text: str) -> list[list[Any]]:
    """Read only the projected inventory columns."""
    data = [json.loads(line) for line in text.splitlines()]
    if any(not isinstance(row, list) for row in data):
        raise ValueError
    return data


def named_resources(
    call: Callable[..., str], kind: str, names: set[str], project: str
) -> tuple[int, bool]:
    """Find both namespaced resources and resources bearing the project label."""
    label = "com.docker.compose.project"
    fmt = (
        f'[{{{{json .Name}}}},{{{{json (.Label "{label}")}}}},'
        f'{{{{json (.Label "com.docker.compose.{kind}")}}}},{{{{json .Driver}}}}]'
    )
    expected_names = {f"{project}_{key}" for key in names}
    selected = [
        (name, scope, key, driver)
        for name, scope, key, driver in rows(call(kind, "ls", "--format", fmt))
        if scope == project or name in expected_names
    ]
    expected_driver = "local" if kind == "volume" else "bridge"
    matches = all(
        scope == project
        and key in names
        and name == f"{project}_{key}"
        and driver == expected_driver
        for name, scope, key, driver in selected
    )
    return len(selected), matches


def inventory(
    call: Callable[..., str],
    project: str,
    root: Path,
    files: tuple[Path, ...],
    model: dict[str, Any],
) -> tuple[Literal["clear", "matching", "ambiguous"], bool]:
    """Require more than a name match and leave all existing resources in place."""
    expected_names = {
        name
        for role in model["services"]
        for name in (f"{project}-{role}-1", f"{project}_{role}_1")
    }
    identifiers = [
        identifier
        for identifier, names, scope in rows(
            call("container", "ls", "--all", "--no-trunc", "--format", _CONTAINER)
        )
        if scope == project or names in expected_names
    ]
    volume_count, volumes_match = named_resources(
        call, "volume", set(model.get("volumes", {})), project
    )
    network_count, networks_match = named_resources(
        call, "network", set(model.get("networks", {})), project
    )
    if not identifiers:
        return ("ambiguous" if volume_count or network_count else "clear"), False
    if len(identifiers) > 24 or not all(_ID.fullmatch(item) for item in identifiers):
        return "ambiguous", False
    containers = rows(call("container", "inspect", "--format", _INSPECT, *identifiers))
    if sorted(row[0] for row in containers) != sorted(identifiers):
        raise ValueError
    expected_files = os.path.normcase(",".join(map(str, files)))
    roles: set[str] = set()
    published = False
    for _, scope, directory, configs, role, oneoff, running, ports in containers:
        if (
            scope != project
            or role not in model["services"]
            or role in roles
            or os.path.normcase(directory or "") != os.path.normcase(str(root))
            or os.path.normcase(configs or "") != expected_files
            or oneoff not in {"False", "false"}
        ):
            return "ambiguous", False
        roles.add(role)
        if role == "dashboard" and running is True:
            published = {"HostIp": "127.0.0.1", "HostPort": str(_PORT)} in (ports or [])
    if not volumes_match or not networks_match:
        return "ambiguous", False
    return "matching", published


def dashboard_port() -> Literal["free", "occupied", "unknown"]:
    """Check whether the loopback port can bind, then release it immediately."""
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
            if os.name == "nt":
                probe.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
            probe.bind(("127.0.0.1", _PORT))
    except OSError as exc:
        return "occupied" if exc.errno in {errno.EADDRINUSE, 10048} else "unknown"
    return "free"
