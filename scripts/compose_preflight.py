# Copyright (c) 2026 Hans Valerie
"""Check fresh local Compose startup prerequisites without changing Docker state."""

import argparse
import ctypes
import json
import os
import platform
import re
import shutil
import struct
import subprocess
import sys
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from stat import S_ISREG
from time import monotonic
from typing import cast

from scripts.preflight_config import (
    ConfigError,
    Model,
    batch_id,
    check_directory_mount,
    check_observer,
    check_tls,
    local_path,
    stream_passwords,
)
from scripts.preflight_project import (
    bridge_candidate_upper_bound,
    dashboard_port,
    inventory,
)

ROOT = Path(__file__).resolve().parents[1]
PROJECT = re.compile(r"[a-z0-9][a-z0-9_-]{0,62}")
VERSION = re.compile(
    r"v?(\d{1,4})\.(\d{1,4})\.(\d{1,4})(?:[-+][\w.+-]{1,48})?", re.ASCII
)
COMMON = {"db1", "db2", "db3", "worker1", "worker2"}
MIB = 1024**2
GIB = 1024**3
ComposeSettings = tuple[list[str], dict[str, str]]


class PreflightError(ValueError):
    """An actionable startup refusal with public text only."""


class UsageError(ValueError):
    """A CLI error whose original input is intentionally omitted."""


def report(level: str, check: str, message: str) -> None:
    """Print stable check identifiers and bounded messages."""
    sys.stdout.write(f"{level} {check}: {message}\n")


@dataclass(frozen=True)
class Selection:
    mode: str
    project: str
    observability: bool
    topology: bool
    fourth: bool
    env_file: Path | None
    raw_owned: bool = False

    @property
    def files(self) -> tuple[Path, ...]:
        base = {
            "standalone": "compose.yaml",
            "batch": "compose.distributed.yaml",
            "stream": "compose.stream.yaml",
        }[self.mode]
        names = [base]
        if self.observability:
            names.append(f"compose.observability.{self.mode}.yaml")
        if self.topology:
            names.append(f"compose.topology.{self.mode}.yaml")
        return tuple(ROOT / name for name in names)

    @property
    def profiles(self) -> tuple[str, ...]:
        if self.mode == "batch":
            return (
                ("distributed", "storage-fourth") if self.fourth else ("distributed",)
            )
        return ("stream",) if self.mode == "stream" else ()

    @property
    def dashboard(self) -> bool:
        return self.mode == "standalone" or self.observability


def selection(argv: Sequence[str] | None) -> Selection:
    """Narrow CLI selection to the checked-in, supported Compose combinations."""
    parser = argparse.ArgumentParser(
        description=__doc__, allow_abbrev=False, exit_on_error=False
    )
    parser.add_argument(
        "--mode", choices=("standalone", "batch", "stream"), default="standalone"
    )
    parser.add_argument(
        "--project",
        help="Required for batch and stream. Standalone defaults to tachyron.",
    )
    parser.add_argument("--observability", action="store_true")
    parser.add_argument(
        "--topology", action="store_true", help="Requires --observability."
    )
    parser.add_argument("--storage-fourth", action="store_true", help="Batch only.")
    parser.add_argument(
        "--env-file", type=Path, help="Private Compose interpolation file."
    )
    args, extra = parser.parse_known_args(argv)
    if extra:
        raise UsageError
    return deployment_selection(
        args.mode,
        args.project,
        args.observability,
        args.topology,
        args.storage_fourth,
        args.env_file,
    )


def deployment_selection(
    mode: str,
    project: str | None,
    observability: bool,
    topology: bool,
    fourth: bool,
    env_file: Path | None,
) -> Selection:
    """Validate the same deployment selectors for preflight and startup."""
    if (
        mode not in {"standalone", "batch", "stream"}
        or (project is not None and not PROJECT.fullmatch(project))
        or (mode == "standalone" and observability)
        or (mode != "standalone" and project is None)
        or (topology and not observability)
        or (fourth and mode != "batch")
    ):
        raise UsageError
    return Selection(
        mode, project or "tachyron", observability, topology, fourth, env_file
    )


class Docker:
    """Use one verified context and a shared deadline for read-only operations."""

    def __init__(self, executable: str) -> None:
        self.executable = executable
        self.context: str | None = None
        self.deadline = monotonic() + 35

    def call(self, *args: str, env: dict[str, str] | None = None) -> str:
        timeout = min(8, self.deadline - monotonic())
        if timeout <= 0:
            raise TimeoutError
        context = ["--context", self.context] if self.context else []
        result = subprocess.run(  # noqa: S603 -- Fixed operations and validated scope, never a shell.
            [self.executable, *context, *args],
            cwd=ROOT,
            env=env,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            timeout=timeout,
            check=False,
        )
        if result.returncode or len(result.stdout) > 2**20:
            raise OSError
        return result.stdout.decode("utf-8").strip()


def version(value: str) -> tuple[int, int, int]:
    match = VERSION.fullmatch(value)
    if not match:
        raise ValueError
    return int(match[1]), int(match[2]), int(match[3])


def verify_context(docker: Docker) -> None:
    """Check the endpoint before contacting the engine, then pin the context."""
    if any(
        os.environ.get(key)
        for key in (
            "DOCKER_HOST",
            "DOCKER_CERT_PATH",
            "DOCKER_TLS_VERIFY",
            "DOCKER_TLS",
        )
    ):
        raise PreflightError(
            "docker-context",
            "Select a supported local Docker context without endpoint or TLS overrides.",
        )
    try:
        name = docker.call("context", "show")
        if not PROJECT.fullmatch(name):
            raise ValueError
        endpoint = docker.call(
            "context", "inspect", "--format", "{{.Endpoints.docker.Host}}", name
        )
    except (OSError, ValueError, subprocess.TimeoutExpired) as exc:
        raise PreflightError(
            "docker-context", "Could not verify the active Docker context."
        ) from exc
    if os.name == "nt":
        local = endpoint.lower() in {
            "npipe:////./pipe/docker_engine",
            "npipe:////./pipe/dockerdesktoplinuxengine",
        }
    else:
        sockets = {"/var/run/docker.sock", str(Path.home() / ".docker/run/docker.sock")}
        if sys.platform == "linux":
            sockets.add(f"/run/user/{os.getuid()}/docker.sock")
        local = endpoint in {f"unix://{path}" for path in sockets}
    if not local:
        raise PreflightError(
            "docker-context",
            "Remote or unverified Docker endpoint. Select a supported local context.",
        )
    docker.context = name
    report("PASS", "docker-context", "Verified a supported local Docker endpoint.")


def engine_info(docker: Docker, mode: str) -> tuple[int, int]:
    """Verify supported engine and plugin, then record bounded resource metadata."""
    try:
        output = docker.call(
            "info",
            "--format",
            "[{{json .OSType}},{{json .Architecture}},{{json .ServerVersion}},"
            "{{json .NCPU}},{{json .MemTotal}},{{json .ContainersRunning}}]",
        )
        os_type, arch, release, cores, memory, running = json.loads(output)
        engine = version(release)
    except (OSError, ValueError, TypeError, subprocess.TimeoutExpired) as exc:
        raise PreflightError(
            "docker-engine",
            "Docker is unavailable or did not report a supported version in time.",
        ) from exc
    if engine < (28, 0, 0) or os_type != "linux":
        raise PreflightError(
            "docker-engine", "Use Docker Engine 28 or newer with Linux containers."
        )
    if mode != "standalone" and arch not in {"x86_64", "amd64"}:
        raise PreflightError(
            "docker-engine",
            "The distributed profiles require a verified Linux x86-64 engine.",
        )
    try:
        compose = version(docker.call("compose", "version", "--short"))
    except (OSError, ValueError, subprocess.TimeoutExpired) as exc:
        raise PreflightError(
            "compose-plugin", "Install a readable Docker Compose plugin."
        ) from exc
    if compose < (2, 0, 0):
        raise PreflightError("compose-plugin", "Use Docker Compose v2 or newer.")
    report(
        "PASS",
        "docker-engine",
        f"Linux engine {'.'.join(map(str, engine))}, Compose {'.'.join(map(str, compose))}.",
    )
    if type(running) is int and running >= 0:
        report(
            "PASS",
            "engine-observation",
            f"Observed {running} running containers on this engine.",
        )
    return cores if type(cores) is int else 0, memory if type(memory) is int else 0


def compose_env(plan: Selection) -> ComposeSettings:
    """Use Compose's interpolation precedence with explicitly selected controls."""
    chosen = (plan.env_file or ROOT / ".env").absolute()
    flags: list[str] = []
    try:
        metadata = local_path(str(chosen)).stat()
        if not S_ISREG(metadata.st_mode) or metadata.st_size > 2**20:
            raise ValueError
        flags = ["--env-file", str(chosen)]
    except FileNotFoundError:
        if plan.env_file is not None or chosen.is_symlink():
            raise PreflightError(
                "compose-env", "Selected environment file is missing."
            ) from None
    except (OSError, ValueError) as exc:
        raise PreflightError(
            "compose-env",
            "The selected Compose environment file must be a small regular local file.",
        ) from exc
    env = {
        key: value
        for key, value in os.environ.items()
        if not key.upper().startswith("COMPOSE_")
    }
    env.update(COMPOSE_DISABLE_ENV_FILE="1", COMPOSE_PROJECT_NAME=plan.project)
    return flags, env


def compose_command(
    plan: Selection,
    settings: ComposeSettings,
    *,
    base: bool = False,
    stream_tools: bool = False,
) -> ComposeSettings:
    """Construct the fixed Compose selection from a single interpolation snapshot."""
    flags, stored_env = settings
    args = ["compose", "--project-directory", str(ROOT), "-p", plan.project, *flags]
    env = stored_env.copy()
    tools = stream_tools or (plan.raw_owned and plan.mode == "stream")
    profiles = plan.profiles + (("stream-tools",) if tools else ())
    env["COMPOSE_PROFILES"] = ",".join(profiles)
    for file in plan.files[:1] if base else plan.files:
        args.extend(("-f", str(file)))
    for profile in profiles:
        args.extend(("--profile", profile))
    return args, env


def render(
    docker: Docker,
    plan: Selection,
    *,
    base: bool = False,
    stream_tools: bool = False,
    settings: ComposeSettings | None = None,
) -> Model:
    """Parse the model privately. Only release allowlisted observations from it."""
    args, env = compose_command(
        plan, settings or compose_env(plan), base=base, stream_tools=stream_tools
    )
    try:
        output = docker.call(
            *args,
            "config",
            "--format",
            "json",
            "--no-path-resolution",
            env=env,
        )
        raw = json.loads(output)
        if not isinstance(raw, dict):
            raise TypeError
        model = cast("Model", raw)
        if model.get("name") != plan.project:
            raise ValueError
    except (OSError, ValueError, TypeError, subprocess.TimeoutExpired) as exc:
        raise PreflightError(
            "compose-config",
            "Compose rejected this model. Check the selected mode's required variables and overlay support.",
        ) from exc
    return model


def model_services(model: Model, plan: Selection) -> Model:
    """Verify the active roster and its only supported host publication."""
    raw = model.get("services")
    if not isinstance(raw, dict):
        raise PreflightError("compose-model", "Compose did not report a service map.")
    services = cast("Model", raw)
    expected = {
        "standalone": {"backend", "dashboard"},
        "batch": COMMON | {"coordinator"},
        "stream": COMMON | {"broker", "stream-init", "consumer"},
    }[plan.mode]
    expected |= {"dashboard"} if plan.dashboard else set()
    expected |= {"db4"} if plan.fourth else set()
    if plan.raw_owned and plan.mode == "stream":
        expected |= {"producer", "operator"}
    if set(services) != expected:
        raise PreflightError(
            "compose-model",
            "The effective service roster differs from the selected mode and overlays.",
        )
    for role, service in services.items():
        ports = service.get("ports", [])
        expected_socket = (
            [("127.0.0.1", "8000", 8080, "tcp")] if role == "dashboard" else []
        )
        if [
            (
                port.get("host_ip"),
                str(port.get("published")),
                port.get("target"),
                port.get("protocol"),
            )
            for port in ports
        ] != expected_socket:
            raise PreflightError(
                "compose-model",
                "The effective published ports differ from the supported loopback boundary.",
            )
    return services


def private_config(
    docker: Docker,
    plan: Selection,
    services: Model,
    settings: ComposeSettings | None = None,
) -> None:
    """Check only private inputs applicable to the selected deployment."""
    if plan.mode == "standalone":
        return
    role = "coordinator" if plan.mode == "batch" else "consumer"
    observer = services[role]
    stable_id = None
    passwords: set[bytes] = set()
    producer: Model = {}
    if plan.mode == "batch":
        base = (
            render(docker, plan, base=True, settings=settings)["services"]
            if plan.observability
            else services
        )
        stable_id = batch_id(base[role])
        check_directory_mount(observer, "/inputs", "TACHYRON_BATCH_INPUT")
    else:
        producer = render(
            docker, plan, base=True, stream_tools=True, settings=settings
        )["services"]["producer"]
        passwords = stream_passwords(services, producer)
        report(
            "UNKNOWN",
            "broker-auth",
            "Broker account grants, credential matches and live JetStream profile require runtime verification.",
        )
    check_tls(services, role)
    if plan.observability:
        check_observer(observer, plan.mode, stable_id, plan.fourth, passwords, producer)
    if plan.topology:
        check_directory_mount(
            observer, "/run/tachyron-topology", "TACHYRON_TOPOLOGY_DIR"
        )
        report(
            "UNKNOWN",
            "topology-freshness",
            "The authenticated API must establish snapshot freshness and scope.",
        )
    report(
        "PASS",
        "host-config",
        "Selected private files and mounts passed host-side checks.",
    )
    report(
        "UNKNOWN",
        "container-access",
        "Verify container UID 10001 and broker access to the private mounts.",
    )


def windows_memory() -> tuple[int | None, int | None]:
    """Read total and available bytes from the Windows memory status API."""
    loader = getattr(ctypes, "windll", None)
    if loader is None:
        return None, None
    buffer = ctypes.create_string_buffer(64)
    struct.pack_into("=I", buffer, 0, len(buffer))
    try:
        observed = loader.kernel32.GlobalMemoryStatusEx(ctypes.byref(buffer))
    except (AttributeError, OSError):
        return None, None
    return struct.unpack_from("=QQ", buffer, 8) if observed else (None, None)


def linux_memory() -> tuple[int | None, int | None]:
    """Read each Linux memory field independently, retaining partial observations."""
    try:
        content = Path("/proc/meminfo").read_text(encoding="ascii")
    except (OSError, UnicodeError):
        return None, None
    info = {
        field: int(value) * 1024
        for field, value in re.findall(
            r"^(MemTotal|MemAvailable):[ \t]+([0-9]{1,16})[ \t]+kB[ \t]*$",
            content,
            re.MULTILINE,
        )
    }
    return info.get("MemTotal"), info.get("MemAvailable")


def host_memory() -> tuple[int | None, int | None]:
    """Observe physical and available memory where the host exposes it."""
    system = platform.system()
    if system == "Windows":
        return windows_memory()
    if system == "Linux":
        return linux_memory()
    return None, None


def report_host_memory() -> None:
    """Report unknown fields explicitly while preserving observed zero values."""
    total, free = host_memory()
    if total is None and free is None:
        report("UNKNOWN", "host-memory", "Host memory observation unavailable.")
        return
    total_text = (
        "total RAM unavailable" if total is None else f"{total / GIB:.2f} GiB total RAM"
    )
    free_text = (
        "available RAM unavailable"
        if free is None
        else f"{free / GIB:.2f} GiB available"
    )
    report(
        "UNKNOWN" if total is None or free is None else "PASS",
        "host-memory",
        f"{total_text}, {free_text}. Host logical CPU count: {os.cpu_count() or 'unknown'}.",
    )


def capacity(services: Model, cores: int, memory: int) -> None:
    """Compare declared caps with totals, without assuming resource reservations."""
    ram = sum(int(service.get("mem_limit", 0)) for service in services.values())
    cpu = sum(float(service.get("cpus", 0)) for service in services.values())
    uncapped = sum(
        not service.get("mem_limit") or not service.get("cpus")
        for service in services.values()
    )
    report(
        "PASS",
        "declared-caps",
        f"{len(services)} services, {ram / MIB:g} MiB and {cpu:g} CPU quota in declared caps. "
        f"{uncapped} services lack at least one cap.",
    )
    if cores <= 0 or memory <= 0:
        report(
            "UNKNOWN", "engine-capacity", "Docker CPU or total memory is unavailable."
        )
    else:
        report(
            "PASS",
            "engine-capacity",
            f"Docker sees {cores} CPUs and {memory / GIB:.2f} GiB total RAM.",
        )
        if ram > memory or cpu > cores:
            report(
                "WARNING",
                "capacity",
                "Combined declared caps exceed a Docker total. Check engine headroom before launching.",
            )
    report_host_memory()
    try:
        free_disk = shutil.disk_usage(ROOT).free
    except OSError:
        report("UNKNOWN", "host-disk", "Checkout filesystem free space unavailable.")
    else:
        report(
            "PASS",
            "host-disk",
            f"{free_disk / GIB:.2f} GiB free on the checkout filesystem.",
        )
    report(
        "UNKNOWN",
        "engine-headroom",
        "Docker workload headroom and engine data disk free space require a local engine-host observation.",
    )


def check_dashboard_port(
    published: bool, project_problem: tuple[str, str] | None
) -> None:
    """Report what the host bind proves and preserve any concurrent ownership refusal."""
    port = dashboard_port()
    if port == "free":
        report(
            "PASS", "dashboard-port", "127.0.0.1:8000 was bindable at observation time."
        )
        return
    if published:
        report(
            "WARNING",
            "dashboard-port",
            "Binding unavailable and the matching project reports a dashboard publication.",
        )
        return
    if project_problem is not None:
        report("BLOCKER", *project_problem)
    reason = (
        "Port occupied by a foreign or unknown listener."
        if port == "occupied"
        else "Port ownership or host binding could not be verified."
    )
    raise PreflightError("dashboard-port", f"Cannot bind 127.0.0.1:8000. {reason}")


def check_namespace(docker: Docker, plan: Selection, model: Model) -> None:
    """Refuse foreign, ambiguous and existing projects before a fresh start."""
    try:
        status, published = inventory(
            docker.call, plan.project, ROOT, plan.files, model
        )
    except (
        OSError,
        ValueError,
        KeyError,
        IndexError,
        TypeError,
        subprocess.TimeoutExpired,
    ) as exc:
        raise PreflightError(
            "project-inventory",
            "Could not verify Docker project ownership within the check budget.",
        ) from exc
    problem = None
    if status == "matching":
        problem = (
            "project-existing",
            "Existing containers match this checkout and Compose file selection. Review before reusing them.",
        )
    elif status == "ambiguous":
        problem = (
            "project-ownership",
            "Existing Docker resources have conflicting or unverified ownership. Review the selected project.",
        )
    if problem is None:
        report(
            "PASS",
            "project-clear",
            "No existing resources matched the selected project namespace or labels.",
        )
    if plan.dashboard:
        check_dashboard_port(published, problem)
    if problem is not None:
        raise PreflightError(*problem)


def docker_client() -> Docker:
    """Resolve and verify a local Docker client without changing engine state."""
    executable = shutil.which("docker")
    if executable is None or (
        os.name == "nt" and Path(executable).suffix.lower() != ".exe"
    ):
        raise PreflightError("docker-cli", "Docker executable unavailable on PATH.")
    docker = Docker(str(Path(executable).absolute()))
    verify_context(docker)
    return docker


def check_startup(
    docker: Docker, plan: Selection, settings: ComposeSettings | None = None
) -> Model:
    """Check fresh-start prerequisites using an already verified Docker context."""
    cores, memory = engine_info(docker, plan.mode)
    model = render(docker, plan, settings=settings)
    services = model_services(model, plan)
    capacity(services, cores, memory)
    check_namespace(docker, plan, model)
    private_config(docker, plan, services, settings)
    return model


def report_bridge_capacity(docker: Docker, networks: int) -> None:
    """Keep partial IPAM observations advisory and sanitized."""
    try:
        candidates = bridge_candidate_upper_bound(docker.call)
    except (
        OSError,
        ValueError,
        TypeError,
        KeyError,
        IndexError,
        subprocess.TimeoutExpired,
    ):
        report(
            "UNKNOWN",
            "docker-network-capacity",
            "Docker's IPv4 pools or local bridge allocations could not be evaluated. Review network capacity before startup.",
        )
        return
    if candidates < networks:
        report(
            "WARNING",
            "docker-network-capacity",
            f"At most {candidates} reported IPv4 pool candidates remain for {networks} Compose networks. Review engine capacity before startup.",
        )
        return
    report(
        "INFO",
        "docker-network-capacity",
        f"At most {candidates} reported IPv4 pool candidates remain after observed local bridge allocations. Docker allocation is unverified.",
    )


def main(argv: Sequence[str] | None = None) -> int:
    """Run preflight and emit only fixed diagnostics and validated measurements."""
    try:
        plan = selection(argv)
        docker = docker_client()
        model = check_startup(docker, plan)
        report_bridge_capacity(docker, len(model.get("networks", {})))
    except (UsageError, argparse.ArgumentError):
        report(
            "BLOCKER", "usage", "Unsupported arguments or mode selection. See --help."
        )
        return 2
    except PreflightError as exc:
        code, message = exc.args
        report("BLOCKER", code, message)
        return 1
    except ConfigError as exc:
        report("BLOCKER", "private-config", str(exc))
        return 1
    except (
        AttributeError,
        OSError,
        ValueError,
        IndexError,
        KeyError,
        TypeError,
        TimeoutError,
        subprocess.TimeoutExpired,
    ):
        report(
            "BLOCKER",
            "observation",
            "A required local observation was invalid, unavailable or timed out.",
        )
        return 1
    except KeyboardInterrupt:
        report("BLOCKER", "interrupted", "Preflight interrupted.")
        return 130
    report(
        "UNKNOWN",
        "readiness",
        "Live quorum, authenticated worker sessions and committed work require runtime observations.",
    )
    report(
        "PASS", "preflight", "Local prerequisites passed for a fresh startup attempt."
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
