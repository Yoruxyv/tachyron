# Copyright (c) 2026 Hans Valerie
"""Collect Cassandra evidence from a fixed Compose project on the operator host."""

import argparse
import json
import re
import subprocess
import sys
from ipaddress import IPv4Address
from pathlib import Path
from tempfile import NamedTemporaryFile
from time import monotonic, process_time, time
from typing import cast
from uuid import UUID

if __package__:
    from .collect_distributed_topology import _docker, _roster, _scope
    from .verify_cassandra_evidence import cassandra_ring, record
else:
    from collect_distributed_topology import _docker, _roster, _scope
    from verify_cassandra_evidence import cassandra_ring, record

_ROLES = ("db1", "db2", "db3", "db4")
_PROBE = Path(__file__).with_name("probe_cassandra_ring.py")
_ROWS = """
import json
from pathlib import Path
from urllib.request import Request, urlopen
token = Path('/run/operator-token').read_text().strip()
request = Request('http://127.0.0.1:8000/api/distributed/v1/summary',
                  headers={'Authorization': 'Bearer ' + token, 'X-Tachyron-Request': '1'})
with urlopen(request, timeout=4) as response:
    view = json.load(response)
print(json.dumps([[row['workload'], row['ordinal']] for row in view['rows'][-8:]]))
"""


def _read_api(deadline: float, api: str, code: str, *args: str) -> object:
    return json.loads(
        _docker(deadline, "exec", api, "/app/.venv/bin/python", "-c", code, *args)
    )


def _tasks(values: list[list[object]]) -> list[tuple[str, int]]:
    partitions: dict[tuple[str, int], tuple[str, int]] = {}
    for workload, ordinal in values:
        if not isinstance(workload, str) or not re.fullmatch(r"[0-9a-f]{32}", workload):
            raise ValueError("Expected a canonical workload ID")
        if type(ordinal) is not int or not 0 <= ordinal < 1000:
            raise ValueError("Expected a task ordinal from 0 to 999")
        partitions[workload, ordinal % 16] = (workload, ordinal)
    if len(partitions) > 8:
        raise ValueError("Select at most eight task partitions")
    return list(partitions.values())


def _membership(deadline: float, db: str, ring: dict[str, object]) -> dict[str, object]:
    output = _docker(deadline, "exec", db, "nodetool", "status", "tachyron_batch")
    status: dict[str, tuple[str, str, str]] = {}
    for match in re.finditer(
        r"^([UD][NLJM])\s+(\S+).*?\b([0-9a-f-]{36})\s+(\S+)\s*$", output, re.MULTILINE
    ):
        state, ip, host_id, rack = match.groups()
        status[UUID(host_id).hex] = (state, ip, rack)
    members = cast("list[dict[str, object]]", ring["members"])
    if set(status) != {node["host_id"] for node in members}:
        raise ValueError("CQL and nodetool membership differ")
    for node in members:
        state, ip, rack = status[str(node["host_id"])]
        if (ip, rack) != (node["endpoint"], node["rack"]):
            raise ValueError("CQL and nodetool endpoint or rack differ")
        node["status"] = state
    return {
        **ring,
        "ring_id": cassandra_ring.fingerprint(
            ring["partitioner"], ring["replication"], members
        ),
    }


def _endpoint_sets(deadline: float, db: str, ring: dict[str, object]) -> None:
    addresses = {
        node["endpoint"]: str(node["host_id"])
        for node in cast("list[dict[str, object]]", ring["members"])
    }
    for placement in cast("list[dict[str, object]]", ring["placements"]):
        key = f"{placement['workload']}:{placement['shard']}"
        endpoints = _docker(
            deadline,
            "exec",
            db,
            "nodetool",
            "getendpoints",
            "tachyron_batch",
            "task_v1",
            key,
        )
        placement["nodetool_replicas"] = sorted(
            addresses[endpoint] for endpoint in endpoints.split()
        )


def _compose_member(roster: dict[str, list[dict[str, object]]], role: str) -> str:
    containers = roster.get(role, [])
    if len(containers) != 1 or containers[0]["state"] != "running":
        raise ValueError(f"No single running container for {role}")
    return str(containers[0]["container_id"])


def _addresses(
    deadline: float, project: str, roster: dict[str, list[dict[str, object]]]
) -> dict[str, str]:
    template = (
        '{{(index .NetworkSettings.Networks "' + project + '_storage").IPAddress}}'
    )
    addresses: dict[str, str] = {}
    for role in _ROLES:
        if role not in roster:
            continue
        container = _compose_member(roster, role)
        ip = _docker(
            deadline, "inspect", "--type", "container", "--format", template, container
        ).strip()
        address = str(IPv4Address(ip))
        if address in addresses:
            raise ValueError("Multiple storage members share a private endpoint")
        addresses[address] = role
    return addresses


def _capture(
    project: str, profile: str, selected: list[list[object]]
) -> dict[str, object]:
    started = time()
    deadline = monotonic() + 85
    service = "consumer" if profile == "stream" else "coordinator"
    allow = (*_ROLES, service)
    roster = _roster(deadline, project, allow)
    api = _compose_member(roster, service)
    db = _compose_member(roster, "db1")
    scope = _scope(deadline, roster[service], project, profile)
    values = selected or cast("list[list[object]]", _read_api(deadline, api, _ROWS))
    tasks = _tasks(values)
    addresses = _addresses(deadline, project, roster)
    roles = json.dumps(addresses)
    code = _PROBE.read_text(encoding="utf-8")

    before = _membership(
        deadline, db, record(_read_api(deadline, api, code, roles, json.dumps(tasks)))
    )
    _endpoint_sets(deadline, db, before)
    after = _membership(
        deadline, db, record(_read_api(deadline, api, code, roles, "[]"))
    )
    if (
        roster != _roster(deadline, project, allow)
        or addresses != _addresses(deadline, project, roster)
        or scope != _scope(deadline, roster[service], project, profile)
    ):
        raise ValueError("Deployment or observer changed during capture")
    deployment, observer = scope
    capture: dict[str, object] = {
        **before,
        "version": 1,
        "project": project,
        "profile": profile,
        "deployment_id": deployment,
        "observer_scope": observer,
        "started_at": started,
        "captured_at": time(),
        "post_ring_id": after["ring_id"],
        "requested_partitions": len(tasks),
    }
    cassandra_ring.check_capture(capture)
    return capture


def _publish(directory: Path, payload: dict[str, object]) -> None:
    raw = json.dumps(payload, separators=(",", ":")).encode()
    if len(raw) > 65536:
        raise ValueError("Cassandra capture exceeds 64 KiB")
    temporary = None
    try:
        with NamedTemporaryFile(
            dir=directory, prefix=".cassandra-", delete=False
        ) as stream:
            temporary = Path(stream.name)
            stream.write(raw)
        temporary.chmod(0o644)
        temporary.replace(directory / "cassandra.json")
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


def main() -> None:
    """Publish one scoped capture, or explicitly invalidate the stale snapshot."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--project", required=True)
    parser.add_argument("--profile", choices=("batch", "stream"), required=True)
    parser.add_argument("--directory", type=Path, required=True)
    parser.add_argument(
        "--task", nargs=2, action="append", default=[], metavar=("WORKLOAD", "ORDINAL")
    )
    args = parser.parse_args()
    if not re.fullmatch(r"[a-z0-9][a-z0-9_-]{0,62}", args.project):
        parser.error("Use a bounded Compose project name")
    started_cpu = process_time()
    try:
        selected: list[list[object]] = [
            [name, int(ordinal)] for name, ordinal in args.task
        ]
        capture = _capture(args.project, args.profile, selected)
        _publish(args.directory, capture)
    except (
        OSError,
        TypeError,
        ValueError,
        KeyError,
        subprocess.SubprocessError,
    ) as error:
        _publish(args.directory, {"version": 1, "indeterminate": True})
        reason = str(error) if isinstance(error, ValueError) else type(error).__name__
        parser.exit(1, f"Cassandra capture withheld: {reason}\n")
    sys.stdout.write(
        json.dumps(
            {
                "ring_id": capture["ring_id"],
                "capture_seconds": cast("float", capture["captured_at"])
                - cast("float", capture["started_at"]),
                "collector_cpu_seconds": process_time() - started_cpu,
            }
        )
        + "\n"
    )


if __name__ == "__main__":
    main()
