# Copyright (c) 2026 Hans Valerie
"""Start a fresh raw, single-slot stream project with clustered JetStream."""

import argparse
import json
import platform
import secrets
import subprocess
from collections.abc import Sequence
from pathlib import Path
from typing import cast

from scripts import deployment_config as private
from scripts import deployment_ownership as ownership
from scripts.compose_launch import interpolation, start_stack, startup_lock
from scripts.compose_preflight import (
    ROOT,
    ComposeSettings,
    Docker,
    PreflightError,
    Selection,
    UsageError,
    compose_command,
    deployment_selection,
    docker_client,
    engine_info,
    report,
    version,
)
from scripts.preflight_config import ConfigError, Model, file_bytes
from scripts.preflight_project import inventory

OVERLAY = ROOT / "compose.stream.cluster.yaml"
BROKERS = ("broker", "broker2", "broker3")
VOLUME_ROLES = (
    "db1",
    "db2",
    "db3",
    "state",
    "outbox",
    "jetstream",
    "jetstream2",
    "jetstream3",
)
NETWORK_ROLES = ("ingress", "storage", "workers", "routes")
SERVICES = (
    *BROKERS,
    "db1",
    "db2",
    "db3",
    "stream-init",
    "consumer",
    "worker1",
    "worker2",
    "producer",
    "operator",
)


def prepare_cluster(root: Path, image: bytes) -> None:
    """Create a private R3 fixture with separate route and client credentials."""
    root = private.private_root(root)
    if ":" in root.as_posix():
        raise ConfigError("Choose a private cluster path without a colon.")
    private.dotenv({"DIRECTORY": root.as_posix()})
    root.mkdir(mode=0o700)
    private.verify_private_root(root)
    private.prepare_tls(root / "tls", "stream")
    environment, _ = private.prepare_stream(root, image)
    routes = root / "routes"
    private.private_subdirectory(routes)
    password = secrets.token_urlsafe(32)
    base = (ROOT / "nats.stream.conf").read_text(encoding="utf-8")
    for node in BROKERS:
        peers = [
            f"nats-route://route:{password}@{peer}-route:6222"
            for peer in BROKERS
            if peer != node
        ]
        config = (
            f"{base}\nserver_name: {node}\ncluster {{\n"
            f'  name: tachyron-local-r3\n  listen: "{node}-route:6222"\n'
            f'  no_advertise: true\n  authorization {{ user: route, password: "{password}" }}\n'
            f"  routes: {json.dumps(peers)}\n}}\n"
        )
        private.write_private(routes / f"{node}.conf", config.encode())
    private.grant_service_reads(
        [
            root / name
            for name in ("tls", "consumer.password", "operator.password", "producer")
        ]
    )
    environment["TACHYRON_STREAM_ROUTES"] = routes.as_posix()
    private.write_private(root / private.ENV_FILE, private.dotenv(environment))


def cluster_command(plan: Selection, *, tools: bool = False) -> ComposeSettings:
    args, env = compose_command(plan, interpolation(plan), stream_tools=tools)
    return [*args, "-f", str(OVERLAY)], env


def require_clear(docker: Docker, plan: Selection) -> None:
    """Reject managed or raw state, including foreign namespaced resources."""
    receipt = ownership.receipt_path(plan.project)
    ownership.require_no_transition(receipt)
    model: Model = {
        "services": dict.fromkeys(SERVICES),
        # Also guard the existing single-broker namespace's default bridge.
        "volumes": dict.fromkeys(VOLUME_ROLES),
        "networks": dict.fromkeys((*NETWORK_ROLES, "default")),
    }
    phase, _ = inventory(docker.call, plan.project, ROOT, (*plan.files, OVERLAY), model)
    if ownership.read_receipt(receipt) is not None or phase != "clear":
        raise PreflightError(
            "cluster-destination",
            "Choose an unused project without Docker resources or an ownership receipt.",
        )


def verify_model(docker: Docker, plan: Selection) -> None:
    """Confirm the generated overlay before creating Docker resources."""
    args, env = cluster_command(plan, tools=True)
    model = cast(
        "Model", json.loads(docker.call(*args, "config", "--format", "json", env=env))
    )
    if (
        model["name"] != plan.project
        or set(model["services"]) != set(SERVICES)
        or set(model["volumes"]) != set(VOLUME_ROLES)
        or set(model["networks"]) != set(NETWORK_ROLES)
    ):
        raise ValueError


def start(plan: Selection, root: Path, source: Path) -> None:
    image = file_bytes(source.resolve(strict=True), 1024 * 1024)
    with startup_lock():
        docker = docker_client()
        engine_info(docker, "stream")
        if docker.call("info", "--format", "{{.KernelVersion}}") != platform.release():
            raise PreflightError(
                "cluster-platform",
                "Clustered streams require a native local Linux engine.",
            )
        if version(docker.call("compose", "version", "--short")) < (2, 24, 4):
            raise PreflightError(
                "compose-plugin",
                "Clustered streams require Docker Compose 2.24.4 or newer.",
            )
        require_clear(docker, plan)
        prepare_cluster(root, image)
        verify_model(docker, plan)
        require_clear(docker, plan)
        args, env = cluster_command(plan)
        start_stack(docker, args, env)
    report("PASS", "cluster-start", "The fresh raw clustered stream started.")


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--project", required=True)
    parser.add_argument("--config-dir", type=Path, required=True)
    parser.add_argument("--input", type=Path, required=True)
    args = parser.parse_args(argv)
    try:
        if platform.system() != "Linux" or platform.machine() != "x86_64":
            raise PreflightError(
                "cluster-platform", "Use a local Linux x86-64 Docker engine."
            )
        root = private.private_root(args.config_dir)
        plan = deployment_selection(
            "stream", args.project, False, False, False, root / private.ENV_FILE
        )
        start(plan, root, args.input)
    except PreflightError as error:
        report("BLOCKER", *error.args)
        return 1
    except (
        UsageError,
        ConfigError,
        OSError,
        ValueError,
        KeyError,
        TypeError,
        subprocess.TimeoutExpired,
    ):
        report(
            "BLOCKER",
            "cluster-start",
            "Could not verify or start the cluster. Preserve the private directory and inspect the selected project.",
        )
        return 1
    except KeyboardInterrupt:
        report(
            "BLOCKER",
            "interrupted",
            "Inspect the private directory and project before retrying.",
        )
        return 130
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
