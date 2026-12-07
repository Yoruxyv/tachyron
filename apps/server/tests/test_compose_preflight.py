# Copyright (c) 2026 Hans Valerie
"""Test the read-only operator contract without depending on a Docker daemon."""

import errno
import json
import os
import struct
import subprocess
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import MagicMock, Mock
from uuid import UUID

import pytest

from scripts import compose_preflight as preflight
from scripts import preflight_config as config
from scripts import preflight_project as projects

SENTINEL = "sentinel-private-value"
ENDPOINT = (
    "npipe:////./pipe/dockerDesktopLinuxEngine"
    if os.name == "nt"
    else "unix:///var/run/docker.sock"
)
INFO = json.dumps(["linux", "amd64", "29.6.2", 16, 16 * preflight.GIB, 3])
PORTS: list[config.Model] = [
    {"host_ip": "127.0.0.1", "published": "8000", "target": 8080, "protocol": "tcp"}
]
STANDALONE: config.Model = {
    "name": "tachyron",
    "services": {
        "backend": {"mem_limit": 4 * preflight.GIB, "cpus": 4},
        "dashboard": {"ports": PORTS},
    },
    "volumes": {"state": {}},
    "networks": {"api": {}, "default": {}},
}


@pytest.fixture
def docker(monkeypatch: pytest.MonkeyPatch) -> Mock:
    """Script fixed Docker metadata, leaving real reporting and parsing in place."""
    for key in ("DOCKER_HOST", "DOCKER_TLS", "DOCKER_TLS_VERIFY", "DOCKER_CERT_PATH"):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setattr(preflight.shutil, "which", Mock(return_value="docker.exe"))
    monkeypatch.setattr(preflight, "dashboard_port", Mock(return_value="free"))
    call = Mock()
    monkeypatch.setattr(preflight.Docker, "call", call)
    return call


def docker_results(model: dict[str, Any] = STANDALONE) -> list[str]:
    return ["local", ENDPOINT, INFO, "5.3.1", json.dumps(model), "", "", ""]


def test_fresh_standalone(docker: Mock, capsys: pytest.CaptureFixture[str]) -> None:
    docker.side_effect = [*docker_results(), "null"]
    assert preflight.main([]) == 0
    output = capsys.readouterr().out
    assert "PASS preflight" in output
    assert "UNKNOWN docker-network-capacity" in output
    assert "UNKNOWN readiness" in output
    assert [call.args[:2] for call in docker.call_args_list] == [
        ("context", "show"),
        ("context", "inspect"),
        ("info", "--format"),
        ("compose", "version"),
        ("compose", "--project-directory"),
        ("container", "ls"),
        ("volume", "ls"),
        ("network", "ls"),
        ("info", "--format"),
    ]


@pytest.mark.parametrize(
    ("subnet", "matching_id", "expected"),
    [
        ("192.0.2.0/24", True, "WARNING docker-network-capacity: At most 0"),
        ("192.0.2.64/26", True, "WARNING docker-network-capacity: At most 1"),
        ("198.51.100.0/24", True, "INFO docker-network-capacity: At most 2"),
        ("198.51.100.0/24", False, "UNKNOWN docker-network-capacity"),
        (SENTINEL, True, "UNKNOWN docker-network-capacity"),
    ],
)
def test_bridge_capacity_preflight(
    docker: Mock,
    capsys: pytest.CaptureFixture[str],
    subnet: str,
    matching_id: bool,
    expected: str,
) -> None:
    network_id = "a" * 64
    observed_id = network_id if matching_id else "b" * 64
    docker.side_effect = [
        *docker_results(),
        '[{"Base":"192.0.2.0/24","Size":25}]',
        network_id,
        json.dumps([observed_id, [{"Subnet": subnet}, {"Subnet": "2001:db8::/64"}]]),
    ]
    assert preflight.main([]) == 0
    output = capsys.readouterr().out
    assert expected in output
    assert "192.0.2." not in output
    assert network_id not in output
    assert SENTINEL not in output
    assert docker.call_args.args == (
        "network",
        "inspect",
        "--format",
        "[{{json .Id}},{{json .IPAM.Config}}]",
        network_id,
    )


@pytest.mark.parametrize(
    "pools",
    [
        "[]",
        '[{"Base":"192.0.2.0/24","Size":true}]',
        '[{"Base":"192.0.2.0/24","Size":25},{"Base":"192.0.2.0/25","Size":25}]',
        '[{"Base":"10.0.0.0/8","Size":32}]',
        SENTINEL,
        subprocess.TimeoutExpired(SENTINEL, 8),
    ],
)
def test_inconclusive_pool_observations_remain_advisory(
    docker: Mock, capsys: pytest.CaptureFixture[str], pools: str | BaseException
) -> None:
    docker.side_effect = [*docker_results(), pools]
    assert preflight.main([]) == 0
    output = capsys.readouterr().out
    assert "UNKNOWN docker-network-capacity" in output
    assert SENTINEL not in output
    assert docker.call_count == len(docker_results()) + 1


def test_missing_docker(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(preflight.shutil, "which", Mock(return_value=None))
    assert preflight.main([]) == 1
    assert "BLOCKER docker-cli" in capsys.readouterr().out


@pytest.mark.parametrize(
    "args",
    [
        ("--project", f"{SENTINEL}/"),
        ("--mode", SENTINEL),
        ("--mode", "batch"),
        ("--topology",),
        ("--storage-fourth",),
        ("--observability",),
        (SENTINEL,),
        ("--env-file",),
        ("--mode", "stream", "--project", "test", "--storage-fourth"),
    ],
)
def test_invalid_selection_fails_before_docker(
    docker: Mock,
    capsys: pytest.CaptureFixture[str],
    args: tuple[str, ...],
) -> None:
    assert preflight.main(args) == 2
    assert SENTINEL not in capsys.readouterr().out
    docker.assert_not_called()


@pytest.mark.parametrize(
    ("outputs", "blocker"),
    [
        (["local", f"ssh://{SENTINEL}"], "docker-context"),
        (["local", "tcp://127.0.0.1:2375"], "docker-context"),
        (["local", ENDPOINT, OSError(SENTINEL)], "docker-engine"),
        (
            ["local", ENDPOINT, json.dumps(["windows", "amd64", "29.6.2", 16, 8, 0])],
            "docker-engine",
        ),
        (
            ["local", ENDPOINT, json.dumps(["linux", "amd64", "27.5.0", 16, 8, 0])],
            "docker-engine",
        ),
        (["local", ENDPOINT, INFO, "1.29.0"], "compose-plugin"),
        (["local", ENDPOINT, INFO, "2.24.0", OSError(SENTINEL)], "compose-config"),
        (
            ["local", ENDPOINT, INFO, "5.3.1", subprocess.TimeoutExpired(SENTINEL, 8)],
            "compose-config",
        ),
    ],
)
def test_docker_failure_is_bounded_and_redacted(
    docker: Mock,
    capsys: pytest.CaptureFixture[str],
    outputs: list[str | BaseException],
    blocker: str,
) -> None:
    docker.side_effect = outputs
    assert preflight.main([]) == 1
    output = capsys.readouterr().out
    assert f"BLOCKER {blocker}" in output
    assert SENTINEL not in output
    assert docker.call_count == len(outputs)


def test_interrupt_and_argv_boundary(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setattr(preflight.shutil, "which", Mock(return_value="docker.exe"))
    monkeypatch.delenv("DOCKER_HOST", raising=False)
    run = Mock(side_effect=KeyboardInterrupt)
    monkeypatch.setattr(preflight.subprocess, "run", run)
    assert preflight.main([]) == 130
    args, kwargs = run.call_args
    assert args[0][1:] == ["context", "show"]
    assert "shell" not in kwargs
    assert 0 < kwargs["timeout"] <= 8
    assert kwargs["stderr"] == subprocess.DEVNULL
    assert "BLOCKER interrupted" in capsys.readouterr().out


@pytest.mark.parametrize(
    ("ownership", "port", "blocker"),
    [
        ("matching", "occupied", "project-existing"),
        ("foreign", "free", "project-ownership"),
        ("foreign", "occupied", "dashboard-port"),
        ("volume-only", "free", "project-ownership"),
        ("clear", "occupied", "dashboard-port"),
        ("clear", "unknown", "dashboard-port"),
    ],
)
def test_namespace_and_port_refusals(
    docker: Mock,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    ownership: str,
    port: str,
    blocker: str,
) -> None:
    output = docker_results()
    monkeypatch.setattr(preflight, "dashboard_port", Mock(return_value=port))
    cid = "a" * 64
    if ownership in {"matching", "foreign"}:
        output[5] = json.dumps([cid, "tachyron-dashboard-1", "tachyron"])
        root = str(preflight.ROOT) if ownership == "matching" else SENTINEL
        output.append(
            json.dumps(
                [
                    cid,
                    "tachyron",
                    root,
                    str(preflight.ROOT / "compose.yaml"),
                    "dashboard",
                    "False",
                    True,
                    [{"HostIp": "127.0.0.1", "HostPort": "8000"}],
                ]
            )
        )
    if ownership == "volume-only":
        output[6] = json.dumps(["tachyron_state", "tachyron", "state", "local"])
    docker.side_effect = output
    assert preflight.main([]) == 1
    report = capsys.readouterr().out
    assert f"BLOCKER {blocker}" in report
    if ownership == "matching":
        assert "matching project reports a dashboard publication" in report
    if ownership == "foreign" and port == "occupied":
        assert report.index("BLOCKER project-ownership") < report.index(
            "BLOCKER dashboard-port"
        )
    assert SENTINEL not in report


def test_unrelated_prefix_is_not_project_ownership(docker: Mock) -> None:
    output = docker_results()
    output[5] = json.dumps(["a" * 64, "tachyron-d6-backend-1", "tachyron-d6"])
    output[6] = json.dumps(["tachyron_d6_state", "tachyron_d6", "state", "local"])
    docker.side_effect = [*output, "null"]
    assert preflight.main([]) == 0


@pytest.mark.parametrize(
    ("failure", "state"),
    [
        (None, "free"),
        (OSError(errno.EADDRINUSE, SENTINEL), "occupied"),
        (PermissionError(SENTINEL), "unknown"),
    ],
)
def test_bind_probe_closes_socket(
    monkeypatch: pytest.MonkeyPatch,
    failure: OSError | None,
    state: str,
) -> None:
    socket = MagicMock()
    monkeypatch.setattr(projects.socket, "socket", Mock(return_value=socket))
    probe = socket.__enter__.return_value
    probe.bind.side_effect = failure
    assert projects.dashboard_port() == state
    probe.bind.assert_called_once_with(("127.0.0.1", 8000))
    socket.__exit__.assert_called_once()
    probe.listen.assert_not_called()


@pytest.mark.parametrize(
    ("cpu", "ram", "level"),
    [
        (2, preflight.GIB, "WARNING capacity"),
        (0, 0, "UNKNOWN engine-capacity"),
    ],
)
def test_capacity_does_not_invent_a_launch_threshold(
    docker: Mock,
    capsys: pytest.CaptureFixture[str],
    cpu: int,
    ram: int,
    level: str,
) -> None:
    outputs = docker_results()
    outputs[2] = json.dumps(["linux", "amd64", "29.6.2", cpu, ram, 0])
    docker.side_effect = [*outputs, "null"]
    assert preflight.main([]) == 0
    assert level in capsys.readouterr().out


@pytest.mark.parametrize(
    ("contents", "expected"),
    [
        ("MemTotal: 1024 kB\n", (1_048_576, None)),
        ("MemTotal: 1024 kB\nMemAvailable: 0 kB\n", (1_048_576, 0)),
        ("MemTotal: broken\nMemAvailable: 1 kB\n", (None, 1024)),
        ("MemTotal: 1024 kB\nMemAvailable:\n", (1_048_576, None)),
        (None, (None, None)),
    ],
)
def test_linux_memory_observes_each_field(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    contents: str | None,
    expected: tuple[int | None, int | None],
) -> None:
    source = tmp_path / "meminfo"
    if contents is not None:
        source.write_text(contents, encoding="ascii")
    monkeypatch.setattr(preflight.platform, "system", Mock(return_value="Linux"))
    monkeypatch.setattr(preflight, "Path", Mock(return_value=source))
    assert preflight.host_memory() == expected


@pytest.mark.parametrize("failure", [False, OSError(SENTINEL)])
def test_windows_memory_api_failure_is_unknown(
    monkeypatch: pytest.MonkeyPatch,
    failure: bool | OSError,
) -> None:
    observe = (
        Mock(return_value=False) if failure is False else Mock(side_effect=failure)
    )
    monkeypatch.setattr(preflight.platform, "system", Mock(return_value="Windows"))
    monkeypatch.setattr(
        preflight.ctypes,
        "windll",
        SimpleNamespace(kernel32=SimpleNamespace(GlobalMemoryStatusEx=observe)),
        raising=False,
    )
    assert preflight.host_memory() == (None, None)
    observe.assert_called_once()


def test_windows_memory_keeps_an_observed_zero(monkeypatch: pytest.MonkeyPatch) -> None:
    buffer = preflight.ctypes.create_string_buffer(64)
    struct.pack_into("=QQ", buffer, 8, preflight.GIB, 0)
    monkeypatch.setattr(preflight.platform, "system", Mock(return_value="Windows"))
    monkeypatch.setattr(
        preflight.ctypes, "create_string_buffer", Mock(return_value=buffer)
    )
    monkeypatch.setattr(
        preflight.ctypes,
        "windll",
        SimpleNamespace(
            kernel32=SimpleNamespace(GlobalMemoryStatusEx=Mock(return_value=True))
        ),
        raising=False,
    )
    assert preflight.host_memory() == (preflight.GIB, 0)


def test_windows_memory_without_ctypes_loader_is_unknown(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(preflight.platform, "system", Mock(return_value="Windows"))
    monkeypatch.delattr(preflight.ctypes, "windll", raising=False)
    assert preflight.host_memory() == (None, None)


@pytest.mark.parametrize(
    ("memory", "diagnostic", "field"),
    [
        ((preflight.GIB, None), "UNKNOWN host-memory", "available RAM unavailable"),
        ((None, preflight.GIB), "UNKNOWN host-memory", "1.00 GiB available"),
        ((preflight.GIB, 0), "PASS host-memory", "0.00 GiB available"),
    ],
)
def test_memory_reporting_preserves_zero_and_unknown(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    memory: tuple[int | None, int | None],
    diagnostic: str,
    field: str,
) -> None:
    monkeypatch.setattr(preflight, "host_memory", Mock(return_value=memory))
    preflight.capacity(STANDALONE["services"], 16, 16 * preflight.GIB)
    output = capsys.readouterr().out
    assert diagnostic in output
    assert field in output


def mount(target: str, path: Path) -> config.Model:
    return {"target": target, "source": str(path), "type": "bind", "read_only": True}


@pytest.mark.parametrize(
    "problem",
    [
        "none",
        "missing",
        "token",
        "document",
        "id",
        "topology",
        "token-reused",
        "limit",
        "oversize",
        "dataset",
    ],
)
def test_batch_observer_private_inputs(
    tmp_path: Path,
    docker: Mock,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    problem: str,
) -> None:
    private = tmp_path / "space é fixture"
    private.mkdir()
    env_file = private / "compose.env"
    env_file.touch()
    token = private / "capability"
    observer = private / "observer.json"
    batch_id = UUID(int=1)
    document: config.Model = {
        "mode": "batch",
        "state": "/state",
        "tls": "/tls",
        "operator_token_file": config.CAPABILITY_MOUNT,
        "listen": "0.0.0.0:5443",
        "cassandra": ["db1", "db2", "db3"],
        "dataset": "/inputs",
        "batch_id": str(batch_id),
    }
    if problem == "id":
        document["batch_id"] = str(UUID(int=2))
    encoded = (SENTINEL if problem == "document" else json.dumps(document)).encode()
    if problem in {"limit", "oversize"}:
        encoded = encoded.ljust(16_384 if problem == "limit" else 16_385)
    observer.write_bytes(encoded)
    if problem != "missing":
        token.write_text(
            SENTINEL if problem == "token" else SENTINEL * 2, encoding="ascii"
        )
    topology = private / "topology"
    if problem != "topology":
        topology.mkdir()
        (topology / "snapshot.json").write_text(SENTINEL, encoding="ascii")
    coordinator = {
        "volumes": [
            mount(
                "/inputs",
                private / "missing-inputs" if problem == "dataset" else private,
            ),
            mount(config.CAPABILITY_MOUNT, token),
            mount("/run/distributed.json", observer),
            mount("/run/tachyron-topology", topology),
        ],
    }
    common_services: dict[str, config.Model] = {
        role: {} for role in preflight.COMMON | {"db4"}
    }
    plan: config.Model = {
        "name": "test-batch",
        "services": {
            **common_services,
            "dashboard": {"ports": PORTS},
            "coordinator": coordinator,
        },
    }
    base: config.Model = {
        "name": "test-batch",
        "services": {"coordinator": {"command": ["--batch-id", str(batch_id)]}},
    }
    tls = Mock()
    monkeypatch.setattr(preflight, "check_tls", tls)
    docker.side_effect = [*docker_results(plan), json.dumps(base), "null"]
    if problem == "token-reused":
        with pytest.raises(config.ConfigError, match="TACHYRON_OBSERVABILITY_TOKEN"):
            config.check_observer(
                coordinator, "batch", batch_id, False, {(SENTINEL * 2).encode()}, {}
            )
        return
    code = preflight.main(
        [
            "--mode",
            "batch",
            "--project",
            "test-batch",
            "--env-file",
            str(env_file),
            "--observability",
            "--topology",
            "--storage-fourth",
        ]
    )
    valid = problem in {"none", "limit"}
    assert code == (0 if valid else 1)
    output = capsys.readouterr().out
    assert SENTINEL not in output
    assert str(private) not in output
    assert str(env_file) in docker.call_args_list[4].args
    assert (
        "UNKNOWN topology-freshness" if valid else "BLOCKER private-config"
    ) in output
    assert tls.call_count == (0 if problem == "dataset" else 1)


def test_stream_scoped_passwords_and_producer_paths(tmp_path: Path) -> None:
    auth = tmp_path / "auth"
    operator = tmp_path / "operator"
    consumer = tmp_path / "consumer"
    publisher = tmp_path / config.PRODUCER_FILE
    for index, path in enumerate((auth, operator, consumer, publisher)):
        path.write_text(f"{SENTINEL}{index}\n", encoding="ascii")
    producer = {"volumes": [mount("/producer", tmp_path)]}
    services = {
        "broker": {"volumes": [mount("/etc/nats/authorization.conf", auth)]},
        "stream-init": {"volumes": [mount("/run/operator-password", operator)]},
        "consumer": {"volumes": [mount(config.CONSUMER_MOUNT, consumer)]},
    }
    assert len(config.stream_passwords(services, producer)) == 3
    observer: config.Model = {
        "consumer_password": config.CONSUMER_MOUNT,
        "producer_password": f"/producer/{config.PRODUCER_FILE.name}",
        "outbox": "/outbox",
        "producer": "producer1",
        "inputs": {"fixture": "/producer/fixture"},
    }
    (tmp_path / "fixture").touch()
    config.observer_broker(observer, producer, producer)
    observer["inputs"] = {"fixture": "/producer/../elsewhere"}
    with pytest.raises(ValueError, match=r"^$"):
        config.observer_broker(observer, producer, producer)
    publisher.write_bytes(consumer.read_bytes())
    with pytest.raises(
        config.ConfigError, match="separate operator, consumer and producer"
    ):
        config.stream_passwords(services, producer)
