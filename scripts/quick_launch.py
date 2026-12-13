# Copyright (c) 2026 Hans Valerie
"""Interactive entry point for native standalone and the managed launcher."""

import json
import os
import shutil
import subprocess
import sys
import webbrowser
from collections.abc import Sequence
from contextlib import ExitStack, closing
from http.client import HTTPConnection, HTTPException
from pathlib import Path
from socket import socket
from time import monotonic, sleep
from typing import cast
from uuid import uuid4

from scripts.compose_preflight import (
    PROJECT,
    ROOT,
    PreflightError,
    docker_client,
    engine_info,
    report,
)
from scripts.deployment_permissions import verify_private_root
from scripts.preflight_config import file_bytes, local_path
from scripts.preflight_project import dashboard_port

PORTS = (5173, 4174, 4173)  # Existing native API origin allowlist.
SERVER = ROOT / "apps/server"
WEB = ROOT / "apps/web"


def executable(name: str, guidance: str) -> str:
    """Find a prerequisite only for the selected mode."""
    if path := shutil.which(name):
        return path
    raise PreflightError(name, guidance)


def run(command: Sequence[str], failure: str, *, cwd: Path = ROOT) -> None:
    """Run a checked setup step with inherited terminal output."""
    if subprocess.run(command, cwd=cwd, check=False).returncode:  # noqa: S603 -- Fixed tools and argument vectors.
        raise PreflightError("quick-launch", failure)


def loopback_free(port: int) -> bool:
    """Check the exact loopback address used by Vite."""
    with socket() as listener:
        try:
            listener.bind(("127.0.0.1", port))
        except OSError:
            return False
        return True


def healthy(port: int, path: str = "/health") -> bool:
    """Check an application endpoint without credentials or external network access."""
    with closing(HTTPConnection("127.0.0.1", port, timeout=1)) as connection:
        try:
            connection.request("GET", path)
            response = connection.getresponse()
            if response.status != 200:
                return False
            if path == "/":
                return b'id="root"' in response.read(4096)
            return json.loads(response.read(512)) == {"status": "ok"}
        except (HTTPException, OSError, ValueError):
            return False


def stop_child(child: subprocess.Popen[bytes]) -> None:
    """Reap only the process started by this invocation."""
    if child.poll() is None:
        child.terminate()
        try:
            child.wait(timeout=5)
        except subprocess.TimeoutExpired:
            child.kill()
            child.wait()


def wait_for_native(
    api: subprocess.Popen[bytes], web: subprocess.Popen[bytes], port: int
) -> None:
    """Require the API, proxy and frontend together before opening the browser."""
    deadline = monotonic() + 30
    while monotonic() < deadline and api.poll() is None and web.poll() is None:
        if healthy(8000) and healthy(port) and healthy(port, "/"):
            return
        sleep(0.25)
    raise PreflightError(
        "native-health",
        "The API or dashboard failed to start. Review the process output above and check the loopback ports.",
    )


def node_version(node: str) -> None:
    """Check the documented Node.js floor before installing frontend dependencies."""
    result = subprocess.run(  # noqa: S603 -- Fixed version probe of the resolved Node.js executable.
        [node, "--version"], capture_output=True, text=True, timeout=10, check=False
    )
    version = result.stdout.strip().removeprefix("v").split(".")
    if (
        result.returncode
        or len(version) != 3
        or version[0] != "24"
        or not version[1].isdigit()
        or int(version[1]) < 18
    ):
        raise PreflightError(
            "node", "Install Node.js 24.18 or later in the 24.x series."
        )


def native(uv: str) -> None:
    """Start the documented native API and Vite under a foreground terminal."""
    node = executable("node", "Install Node.js 24.18+ in the 24.x series with npm 11.")
    npm = executable(
        "npm.cmd" if os.name == "nt" else "npm", "Install npm 11 with Node.js."
    )
    node_version(node)
    port = next((port for port in PORTS if loopback_free(port)), None)
    if dashboard_port() != "free" or port is None:
        raise PreflightError(
            "native-port",
            "Free API port 8000 and one dashboard port (5173, 4174 or 4173). Stop the current deployment using its original startup controls.",
        )
    run(
        [
            uv,
            "sync",
            "--locked",
            "--project",
            str(SERVER),
            "--no-dev",
            "--extra",
            "api",
        ],
        "The locked API install failed. Check Python, dependency access and the uv output.",
    )
    run(
        [npm, "ci"],
        "The frontend install failed. Check npm 11 and registry access.",
        cwd=WEB,
    )
    # Resolve the project interpreter with uv, then own the actual server child.
    result = subprocess.run(  # noqa: S603 -- Fixed interpreter query of the locked project.
        [
            uv,
            "run",
            "--project",
            str(SERVER),
            "--no-sync",
            "python",
            "-c",
            "import sys; print(sys.executable)",
        ],
        cwd=ROOT,
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    interpreter = Path(result.stdout.strip())
    if result.returncode or not interpreter.is_absolute() or not interpreter.is_file():
        raise PreflightError(
            "python", "Could not resolve the locked project interpreter."
        )
    with ExitStack() as children:
        api = subprocess.Popen(  # noqa: S603 -- Direct child using the resolved project interpreter.
            [
                str(interpreter),
                "-m",
                "uvicorn",
                "tachyron.api:app",
                "--host",
                "127.0.0.1",
                "--port",
                "8000",
            ],
            cwd=ROOT,
        )
        children.callback(stop_child, api)
        web = subprocess.Popen(  # noqa: S603 -- Same Vite entry point as npm run dev.
            [node, str(WEB / "node_modules/vite/bin/vite.js"), "--port", str(port)],
            cwd=WEB,
            env={**os.environ, "TACHYRON_API_URL": "http://127.0.0.1:8000"},
        )
        children.callback(stop_child, web)
        wait_for_native(api, web, port)
        url = f"http://127.0.0.1:{port}/"
        report(
            "PASS",
            "native-dashboard",
            f"Ready at {url}. Press Ctrl+C in this terminal to stop.",
        )
        try:
            if not webbrowser.open(url, new=2):
                report("WARNING", "dashboard-browser", f"Open {url} in your browser.")
        except webbrowser.Error:
            report("WARNING", "dashboard-browser", f"Open {url} in your browser.")
        try:
            while api.poll() is None and web.poll() is None:
                sleep(0.25)
        except KeyboardInterrupt:
            return
        raise PreflightError(
            "native-process", "A local server exited. Review its output and relaunch."
        )


def managed_selection(mode: str) -> tuple[list[str], str]:
    """Create a fresh project name and collect only the relevant workload input."""
    prompt = (
        "Folder of grayscale batch images"
        if mode == "batch"
        else "Stream image file (at most 1 MiB)"
    )
    value = input(f"{prompt}: ").strip().strip('"')
    source = Path(value).expanduser()
    if not value or (not source.is_dir() if mode == "batch" else not source.is_file()):
        raise PreflightError("workload-input", f"Choose an existing {prompt.lower()}.")
    project = f"tachyron-{mode}-{uuid4().hex[:12]}"
    # The existing provisioner creates and protects this child directory.
    config = Path.home().resolve() / project
    return ["--mode", mode, "--project", project, "--config-dir", str(config)], str(
        source.absolute()
    )


def managed(uv: str, mode: str) -> None:
    """Delegate every mutation to the existing managed launcher."""
    engine_info(docker_client(), mode)
    if dashboard_port() != "free":
        raise PreflightError(
            "dashboard-port",
            "Port 8000 is occupied or unavailable. Stop the local standalone API or the current managed deployment first.",
        )
    selection, source = managed_selection(mode)
    command = [
        uv,
        "run",
        "--locked",
        "--project",
        str(SERVER),
        "--extra",
        "dev",
        "python",
        "-m",
        "scripts.compose_launch",
    ]
    report(
        "INFO",
        "managed-project",
        f"Project {selection[3]} uses private configuration at {selection[5]}. Keep this folder path to reopen the dashboard.",
    )
    run(
        [*command, "prepare", *selection, "--input", source],
        "Preparation failed. Review the input and private configuration diagnostic above.",
    )
    run(
        [*command, "start", *selection],
        "Startup failed. Use launcher status with the printed project and private directory before retrying.",
    )
    report(
        "PASS",
        "dashboard-access",
        "The dashboard and authenticated API are ready. Check worker and storage status before starting a workload.",
    )
    run(
        [*command, "open-dashboard", *selection],
        "The deployment is running. Retry open-dashboard with the same project and private directory.",
    )


def reopen_managed() -> None:
    """Recover a managed selection from its private preparation marker."""
    value = (
        input("Private configuration folder printed at startup: ").strip().strip('"')
    )
    if not value:
        return
    try:
        root = local_path(str(Path(value).expanduser()))
        if root != root.resolve():
            raise ValueError
        verify_private_root(root)
        raw: object = json.loads(file_bytes(root / "deployment.json", 4096))
        if not isinstance(raw, dict):
            raise TypeError
        marker = cast("dict[str, object]", raw)
        mode, project = marker["mode"], marker["project"]
        topology, fourth = marker["topology"], marker["fourth"]
        if (
            marker["version"] != 1
            or not isinstance(mode, str)
            or mode not in {"batch", "stream"}
            or not isinstance(project, str)
            or not PROJECT.fullmatch(project)
            or type(topology) is not bool
            or type(fourth) is not bool
        ):
            raise ValueError
    except (ValueError, OSError, KeyError, TypeError, RuntimeError) as exc:
        raise PreflightError(
            "private-config",
            "Choose the original private configuration folder from launcher startup.",
        ) from exc
    selection = ["--mode", mode, "--project", project, "--config-dir", str(root)]
    if topology:
        selection.append("--topology")
    if fourth:
        selection.append("--storage-fourth")
    run(
        [sys.executable, "-m", "scripts.compose_launch", "open-dashboard", *selection],
        "Could not reopen the dashboard. Use launcher status with the original deployment options.",
    )


def quick_launch() -> None:
    """Select a mode interactively and run only its prerequisite checks."""
    if not sys.stdin.isatty():
        raise PreflightError(
            "quick-launch",
            "Use an interactive terminal or the explicit launcher commands.",
        )
    sys.stdout.write(
        "1. Standalone (native)\n2. Distributed Batch\n3. Distributed Stream\n"
        "4. Reopen a managed dashboard\n"
    )
    try:
        choice = input("Choose 1, 2, 3 or 4 (Enter to cancel): ").strip()
        if not choice:
            return
        if choice == "4":
            reopen_managed()
            return
        if choice not in {"1", "2", "3"}:
            raise PreflightError(
                "quick-launch", "Choose 1, 2, 3 or 4 and run Quick Launch again."
            )
        uv = executable(
            "uv", "Install uv and open a new terminal before running Quick Launch."
        )
        if choice == "1":
            native(uv)
        else:
            managed(uv, "batch" if choice == "2" else "stream")
    except EOFError:
        sys.stdout.write("Quick Launch cancelled.\n")
