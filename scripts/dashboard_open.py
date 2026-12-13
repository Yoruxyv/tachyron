# Copyright (c) 2026 Hans Valerie
"""Open the verified local dashboard with a short-lived operator grant."""

import json
import re
import subprocess
import webbrowser
from http.client import HTTPConnection, HTTPException
from typing import TYPE_CHECKING

from scripts import deployment_ownership as ownership
from scripts.compose_preflight import PreflightError
from scripts.preflight_config import Model

if TYPE_CHECKING:
    from scripts.compose_launch import OwnedDeployment

_URL = "http://127.0.0.1:8000"
_OPEN_PATH = "/open-dashboard"
_TARGET_PATH = "/api/distributed/v1/dashboard-grant"
_MARKER = b'<meta name="tachyron-dashboard-grant" content="1"'
_ISSUE = r"""
import json
import sys
from http.client import HTTPConnection
from pathlib import Path

with Path('/run/operator-token').open('rb') as capability:
    token = capability.read(131).decode('ascii').rstrip('\r\n')
connection = HTTPConnection('127.0.0.1', 8000, timeout=3)
try:
    connection.request('POST', '/api/distributed/v1/dashboard-grant', headers={
        'X-Tachyron-Request': '1',
        'X-Tachyron-Dashboard-Target': sys.argv[1],
        'Authorization': 'Bearer ' + token,
    })
    response = connection.getresponse()
    if response.status != 200:
        raise SystemExit(1)
    grant = json.loads(response.read(128))['grant']
    sys.stdout.write(grant)
finally:
    connection.close()
"""


def _completed_batch_workers(rows: list[Model]) -> bool:
    """Allow clean one-shot worker exits while the batch dashboard remains usable."""
    return all(
        (row["State"] == "running" and row["Health"] in {"", "healthy"})
        or (
            row["Service"] in {"worker1", "worker2"}
            and row["State"] == "exited"
            and row["ExitCode"] == 0
        )
        for row in rows
    )


def _owned_endpoints(
    deployment: "OwnedDeployment", current: ownership.Observation
) -> tuple[str, str]:
    """Resolve only the dashboard and API IDs in the observed receipt."""
    if current.phase == "stopped" or not current.published:
        raise PreflightError(
            "dashboard-binding",
            "The owned deployment and its dashboard must be running.",
        )
    services = ownership.listed_services(
        deployment.docker, deployment.args, deployment.env
    )
    identifiers = {row["Service"]: row["ID"] for row in services}
    backend = "coordinator" if deployment.plan.mode == "batch" else "consumer"
    if (
        len(identifiers) != len(services)
        or frozenset(identifiers.values()) != current.containers
        or not {"dashboard", backend} <= identifiers.keys()
    ):
        raise PreflightError("deployment-conflict", "Owned service identities changed.")
    if current.phase != "running" and not (
        deployment.plan.mode == "batch" and _completed_batch_workers(services)
    ):
        raise PreflightError(
            "dashboard-binding",
            "Keep the owned dashboard and API running. Check launcher status for stopped or unhealthy services.",
        )
    return identifiers["dashboard"], identifiers[backend]


def _verify_binding(deployment: "OwnedDeployment", dashboard: str) -> None:
    ports: dict[str, object] | None = json.loads(
        deployment.docker.call(
            "container",
            "inspect",
            "--format",
            "{{json .NetworkSettings.Ports}}",
            dashboard,
        )
    )
    if not isinstance(ports, dict) or {
        key: value for key, value in ports.items() if value
    } != {"8080/tcp": [{"HostIp": "127.0.0.1", "HostPort": "8000"}]}:
        raise PreflightError(
            "dashboard-binding", "The owned dashboard must publish only 127.0.0.1:8000."
        )


def _gateway_target(*, check_frontend: bool = False) -> str:
    connection = HTTPConnection("127.0.0.1", 8000, timeout=3)
    try:
        if check_frontend:
            connection.request("GET", _OPEN_PATH)
            page = connection.getresponse()
            if page.status != 200 or _MARKER not in page.read(16384):
                raise ValueError
            connection.close()
        connection.request("GET", _TARGET_PATH, headers={"X-Tachyron-Request": "1"})
        response = connection.getresponse()
        if response.status != 200:
            raise ValueError
        target = json.loads(response.read(128))["target"]
        if re.fullmatch(r"[0-9a-f]{64}", target) is None:
            raise ValueError
    except (HTTPException, OSError, ValueError, TypeError, KeyError):
        raise PreflightError(
            "dashboard-version",
            "Could not verify grant support on the local dashboard and API. Use manual access on older containers.",
        ) from None
    finally:
        connection.close()
    return target


def open_dashboard(
    deployment: "OwnedDeployment", current: ownership.Observation
) -> None:
    """Prove loopback routes to the owned API, then open only that dashboard."""
    dashboard, api = _owned_endpoints(deployment, current)
    _verify_binding(deployment, dashboard)
    target = _gateway_target(check_frontend=True)
    try:
        grant = deployment.docker.call(
            "exec",
            api,
            "/app/.venv/bin/python",
            "-c",
            _ISSUE,
            target,
            env=deployment.env,
        )
    except (OSError, TimeoutError, subprocess.TimeoutExpired):
        raise PreflightError(
            "dashboard-grant",
            "The owned API did not authorize a grant for the verified gateway.",
        ) from None
    if re.fullmatch(r"[A-Za-z0-9_-]{43}", grant) is None:
        raise PreflightError(
            "dashboard-grant", "The owned API did not return a valid grant."
        )
    _verify_binding(deployment, dashboard)
    if _gateway_target() != target:
        raise PreflightError(
            "dashboard-binding", "The dashboard gateway changed before opening."
        )
    # A distinct path forces a document load even if the default browser reuses a tab.
    try:
        opened = webbrowser.open(f"{_URL}{_OPEN_PATH}#distributed?grant={grant}", new=2)
    except webbrowser.Error:
        opened = False
    if not opened:
        raise PreflightError(
            "dashboard-browser", "Could not open the local default browser."
        )
