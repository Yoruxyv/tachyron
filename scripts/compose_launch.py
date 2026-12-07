# Copyright (c) 2026 Hans Valerie
"""Prepare and explicitly start a new local Tachyron Compose deployment."""

import argparse
import json
import subprocess
from collections.abc import Generator, Sequence
from contextlib import contextmanager
from hashlib import sha256
from http.client import HTTPConnection, HTTPException
from pathlib import Path
from tempfile import gettempdir
from time import monotonic, sleep

from scripts.compose_preflight import (
    ROOT,
    ComposeSettings,
    Docker,
    PreflightError,
    Selection,
    UsageError,
    check_namespace,
    check_startup,
    compose_command,
    compose_env,
    deployment_selection,
    docker_client,
    report,
)
from scripts.preflight_config import ConfigError, Model, bind, disjoint_batch_dataset

WAIT_TIMEOUT = 420
START_TIMEOUT = 720
READ_FILES = """
import os
import sys
from pathlib import Path
if os.getuid() != 10001:
    sys.exit(1)
for value in sys.argv[1:]:
    path = Path(value)
    if path.is_dir():
        with os.scandir(path):
            pass
    else:
        with path.open('rb') as stream:
            stream.read(1)
"""
AUTH_PROBE = """
from http.client import HTTPConnection
from pathlib import Path
connection = HTTPConnection('127.0.0.1', 8000, timeout=3)
path = '/api/distributed/v1/summary'
headers = {'X-Tachyron-Request': '1'}
try:
    connection.request('GET', path, headers=headers)
    denied = connection.getresponse()
    status = denied.status
    denied.read(1024)
    connection.close()
    if status != 401:
        raise SystemExit(1)
    with Path('/run/operator-token').open('rb') as capability:
        token = capability.read(131).decode('ascii').strip()
    connection.request('GET', path, headers={**headers, 'Authorization': 'Bearer ' + token})
    if connection.getresponse().status != 200:
        raise SystemExit(1)
finally:
    connection.close()
"""


def parse(
    argv: Sequence[str] | None,
) -> tuple[str, Selection, Path | None, Path | None]:
    """Require an explicit action and constrain distributed flags to managed bundles."""
    parser = argparse.ArgumentParser(
        description=__doc__, exit_on_error=False, allow_abbrev=False
    )
    parser.add_argument("action", nargs="?", choices=("prepare", "start"))
    parser.add_argument(
        "--mode", choices=("standalone", "batch", "stream"), default="standalone"
    )
    parser.add_argument("--project")
    parser.add_argument(
        "--config-dir",
        type=Path,
        help="Private directory for a distributed deployment.",
    )
    parser.add_argument(
        "--input",
        type=Path,
        help="Batch input directory or one stream input file for prepare.",
    )
    parser.add_argument("--topology", action="store_true")
    parser.add_argument("--storage-fourth", action="store_true")
    parser.add_argument(
        "--env-file", type=Path, help="Explicit standalone interpolation file."
    )
    args, extra = parser.parse_known_args(argv)
    distributed = args.mode != "standalone"
    if (
        extra
        or args.action is None
        or distributed != (args.config_dir is not None)
        or (distributed and args.env_file is not None)
        or (args.action == "prepare" and (not distributed or args.input is None))
        or (args.action == "start" and args.input is not None)
    ):
        raise UsageError
    env_file = args.config_dir / "compose.env" if distributed else args.env_file
    plan = deployment_selection(
        args.mode,
        args.project,
        distributed,
        args.topology,
        args.storage_fourth,
        env_file,
    )
    return args.action, plan, args.config_dir, args.input


@contextmanager
def startup_lock() -> Generator[None, None, None]:
    """Serialize launcher attempts in the current user's temporary directory."""
    lock = Path(gettempdir()) / "tachyron-compose-start.lock"
    try:
        lock.mkdir(mode=0o700)
    except FileExistsError:
        raise PreflightError(
            "startup-lock",
            "Another startup may be active. Inspect the launcher lock before retrying.",
        ) from None
    try:
        yield
    finally:
        lock.rmdir()


def interpolation(plan: Selection) -> ComposeSettings:
    """Use one settings snapshot and isolate bundle-managed variables from the shell."""
    flags, env = compose_env(plan)
    if plan.mode != "standalone":
        env = {
            key: value
            for key, value in env.items()
            if not key.upper().startswith("TACHYRON_")
        }
    env["COMPOSE_REMOVE_ORPHANS"] = "false"
    return flags, env


def fingerprint(plan: Selection, settings: ComposeSettings) -> tuple[bytes, ...]:
    """Detect changes to Compose files or the chosen interpolation file during checks."""
    flags, _ = settings
    files = (*plan.files, Path(flags[1])) if flags else plan.files
    return tuple(sha256(path.read_bytes()).digest() for path in files)


def start_stack(docker: Docker, args: list[str], env: dict[str, str]) -> None:
    """Request one bounded, non-recreating Compose startup."""
    if docker.context is None:
        raise PreflightError(
            "docker-context", "A verified local Docker context is required."
        )
    cmd = [
        docker.executable,
        "--context",
        docker.context,
        *args,
        "up",
        "--detach",
        "--build",
        "--no-recreate",
        "--wait",
        "--wait-timeout",
        str(WAIT_TIMEOUT),
    ]
    try:
        result = subprocess.run(  # noqa: S603 -- Fixed startup operation for the verified Compose selection.
            cmd,
            cwd=ROOT,
            env=env,
            timeout=START_TIMEOUT,
            check=False,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.PIPE,
        )
    except (OSError, subprocess.TimeoutExpired):
        raise PreflightError(
            "startup",
            "Docker startup was interrupted or timed out. Inspect the selected project for partial resources.",
        ) from None
    if result.returncode:
        if b"all predefined address pools have been fully subnetted" in result.stderr:
            raise PreflightError(
                "startup",
                "Docker's default network address pools are exhausted. Review network capacity before retrying.",
            )
        raise PreflightError(
            "startup",
            "Compose did not confirm startup. Inspect the selected project for partial resources.",
        )
    report(
        "PASS",
        "containers",
        "Compose confirmed the expected service startup conditions.",
    )


def dashboard_responds() -> bool:
    """Check loopback HTTP health without sending any operator capability."""
    connection = HTTPConnection("127.0.0.1", 8000, timeout=2)
    try:
        connection.request("GET", "/health")
        response = connection.getresponse()
        return response.status == 200 and json.loads(response.read(512)) == {
            "status": "ok"
        }
    except (OSError, HTTPException, ValueError):
        return False
    finally:
        connection.close()


def dashboard_health() -> None:
    """Allow the gateway to bind after Compose observes a running container."""
    deadline = monotonic() + 12
    while monotonic() < deadline:
        if dashboard_responds():
            report(
                "PASS",
                "dashboard-health",
                "Loopback dashboard and API health are reachable.",
            )
            return
        sleep(0.25)
    raise PreflightError(
        "dashboard-health",
        "The dashboard HTTP health probe failed. Inspect the selected project.",
    )


def verify_container_files(
    docker: Docker,
    args: list[str],
    env: dict[str, str],
    plan: Selection,
) -> None:
    """Exercise the required mounts under each running service's configured UID."""
    role = "coordinator" if plan.mode == "batch" else "consumer"
    tls = ("/tls/ca.pem", "/tls/cert.pem", "/tls/key.pem")
    paths = (*tls, "/tls/allow.json", "/run/distributed.json", "/run/operator-token")
    if plan.mode == "batch":
        paths += ("/inputs",)
    else:
        paths += ("/run/consumer-password", "/producer/password", "/producer/input")
    if plan.topology:
        paths += ("/run/tachyron-topology",)
    for service, mounts in ((role, paths), ("worker1", tls), ("worker2", tls)):
        try:
            docker.call(
                *args,
                "exec",
                "-T",
                service,
                "/app/.venv/bin/python",
                "-c",
                READ_FILES,
                *mounts,
                env=env,
            )
        except (OSError, subprocess.TimeoutExpired):
            raise PreflightError(
                "container-access",
                f"Could not verify required mounts as UID 10001 in {service}.",
            ) from None
    report(
        "PASS",
        "container-access",
        "Running services could access the required private mounts as UID 10001.",
    )


def verify_operator(
    docker: Docker, args: list[str], env: dict[str, str], mode: str
) -> None:
    """Probe the API from its own container so the token never enters host argv or output."""
    role = "coordinator" if mode == "batch" else "consumer"
    try:
        docker.call(
            *args,
            "exec",
            "-T",
            role,
            "/app/.venv/bin/python",
            "-c",
            AUTH_PROBE,
            env=env,
        )
    except (OSError, subprocess.TimeoutExpired):
        raise PreflightError(
            "operator-access",
            "The operator API access check failed. Inspect the selected API service.",
        ) from None
    report(
        "PASS",
        "operator-access",
        "The API denied a missing capability and accepted the mounted operator token.",
    )
    report(
        "UNKNOWN",
        "workload-readiness",
        "Use Distributed diagnostics and Infrastructure for dependencies, worker sessions and committed results. Workloads start only on operator request.",
    )


def check_batch_dataset_mount(model: Model, env_file: Path | None) -> None:
    """Keep the effective coordinator dataset bind separate from the managed bundle."""
    if env_file is None:
        raise UsageError
    dataset = bind(model["services"]["coordinator"], "/inputs")
    disjoint_batch_dataset(dataset, env_file.parent)


def start(plan: Selection) -> None:
    """Check and start the same invocation, keeping failed resources for inspection."""
    with startup_lock():
        docker = docker_client()
        settings = interpolation(plan)
        before = fingerprint(plan, settings)
        model = check_startup(docker, plan, settings)
        report("PASS", "preflight", "Fresh startup prerequisites passed.")
        check_namespace(docker, plan, model)
        if fingerprint(plan, settings) != before:
            raise PreflightError(
                "compose-config",
                "Compose inputs changed during preflight. Run startup again.",
            )
        if plan.mode == "batch":
            check_batch_dataset_mount(model, plan.env_file)
        args, env = compose_command(plan, settings)
        start_stack(docker, args, env)
        dashboard_health()
        if plan.mode == "standalone":
            return
        docker.deadline = monotonic() + 35
        verify_container_files(docker, args, env, plan)
        verify_operator(docker, args, env, plan.mode)


def main(argv: Sequence[str] | None = None) -> int:
    """Run one explicit launcher operation with sanitized outcomes."""
    try:
        action, plan, root, source = parse(argv)
        if root is not None:
            from scripts.deployment_config import prepare, verify_bundle  # noqa: PLC0415 -- TLS tooling is distributed-only.

            if action == "prepare" and source is not None:
                prepare(root, plan, source)
                report(
                    "PASS",
                    "prepared",
                    "Private configuration was created for the selected project.",
                )
                return 0
            verify_bundle(root, plan)
            report(
                "PASS",
                "prepared",
                "Private configuration matches the selected project.",
            )
        start(plan)
    except (UsageError, argparse.ArgumentError):
        report("BLOCKER", "usage", "Unsupported launcher arguments. See --help.")
        return 2
    except ImportError:
        report(
            "BLOCKER",
            "credentials",
            "Use the locked development environment for distributed TLS provisioning.",
        )
        return 1
    except PreflightError as exc:
        check, message = exc.args
        report("BLOCKER", check, message)
        return 1
    except ConfigError as exc:
        report("BLOCKER", "private-config", str(exc))
        return 1
    except (
        OSError,
        ValueError,
        TypeError,
        KeyError,
        IndexError,
        TimeoutError,
        subprocess.TimeoutExpired,
    ):
        report(
            "BLOCKER",
            "launcher",
            "A required launcher operation failed. Check files, permissions and partial resources before retrying.",
        )
        return 1
    except KeyboardInterrupt:
        report(
            "BLOCKER",
            "interrupted",
            "Interrupted. Inspect the selected project and private directory before retrying.",
        )
        return 130
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
