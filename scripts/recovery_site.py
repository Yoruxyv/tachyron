# Copyright (c) 2026 Hans Valerie
"""Run offline recovery operations against one stock launcher selection."""

import json
from dataclasses import dataclass
from tempfile import TemporaryFile
from time import monotonic, sleep
from typing import BinaryIO, cast
from uuid import UUID

from scripts import backup_archive as private
from scripts import deployment_ownership as ownership
from scripts.compose_backup import docker_operation, revision
from scripts.compose_launch import OwnedDeployment
from scripts.compose_preflight import ROOT, Docker, PreflightError
from scripts.preflight_config import Model
from scripts.recovery_archive import MAX_CHECKPOINT, PYTHON, encode, hash_stream

_STORAGE = ("db1", "db2", "db3")


@dataclass(frozen=True)
class Site:
    """Operations scoped to a rendered and receipt-checked raw selection."""

    owned: OwnedDeployment

    @property
    def mode(self) -> str:
        return self.owned.plan.mode

    @property
    def project(self) -> str:
        return self.owned.plan.project

    @property
    def docker(self) -> Docker:
        return self.owned.docker

    @property
    def service(self) -> str:
        return "coordinator" if self.mode == "batch" else "operator"

    def operation(self, *args: str, timeout: int = 120) -> None:
        docker_operation(
            self.docker, [*self.owned.args, *args], env=self.owned.env, timeout=timeout
        )
        self.docker.deadline = monotonic() + 35

    def selected(self) -> str:
        return ownership.selection_key(
            self.docker,
            self.owned.plan,
            self.owned.args,
            self.owned.model,
            self.owned.current_inputs(),
        )

    def observe(self, *, bound: bool = True) -> ownership.Observation:
        self.docker.deadline = monotonic() + 35
        current = (
            self.owned.observe()
            if bound
            else ownership.observe(
                self.docker,
                self.owned.plan,
                self.owned.model,
                self.owned.args,
                self.owned.env,
            )
        )
        ownership.require_exclusive_volumes(
            self.docker, self.owned.model, current.containers
        )
        return current

    def stopped(self, *, bound: bool = True) -> ownership.Observation:
        current = self.observe(bound=bound)
        if current.phase != "stopped":
            raise PreflightError(
                "recovery-quiescence",
                "Stop every owned service and stream tool before offline recovery.",
            )
        return current

    def engine(self) -> str:
        self.docker.deadline = monotonic() + 35
        engine = self.docker.call("info", "--format", "{{.ID}}")
        platform = self.docker.call("info", "--format", "{{.OSType}}/{{.Architecture}}")
        if not engine or platform not in {"linux/x86_64", "linux/amd64"}:
            raise PreflightError(
                "recovery-engine",
                "Distributed recovery requires qualified Linux x64 Docker.",
            )
        return engine

    def compatibility(self) -> str:
        files = self.owned.plan.files
        if self.mode == "stream":
            files = (*files, ROOT / "nats.stream.conf")
        return ownership.digest(
            [self.mode, revision(), [path.read_bytes().hex() for path in files]]
        )

    def images(self) -> dict[str, str]:
        rows = ownership.listed_services(self.docker, self.owned.args, self.owned.env)
        result: dict[str, str] = {}
        for row in rows:
            identity, service = row["ID"], row["Service"]
            if (
                not ownership.CONTAINER_ID.fullmatch(identity)
                or service not in self.owned.model["services"]
            ):
                raise ValueError
            image = self.docker.call(
                "container", "inspect", "--format", "{{.Image}}", identity
            )
            if not private.IMAGE_ID.fullmatch(image):
                raise ValueError
            result[service] = image
        if set(result) != set(self.owned.model["services"]):
            raise ValueError
        return result

    def stage_images(self, images: dict[str, str]) -> None:
        services = self.owned.model["services"]
        if set(images) != set(services):
            raise ValueError
        for service, image in sorted(images.items()):
            if (
                not private.IMAGE_ID.fullmatch(image)
                or self.docker.call("image", "inspect", "--format", "{{.Id}}", image)
                != image
            ):
                raise ValueError
            if "build" in services[service]:
                self._tag_image(service, image)

    def _tag_image(self, service: str, image: str) -> None:
        tag = f"{self.project}-{service}:latest"
        tagged = self.docker.call(
            "image", "ls", "--no-trunc", "-q", "--filter", f"reference={tag}"
        )
        if tagged and tagged != image:
            raise PreflightError(
                "recovery-images",
                "A destination image tag refers to a different image.",
            )
        docker_operation(self.docker, ["image", "tag", image, tag], timeout=10)

    def start_dependencies(self) -> None:
        roles = (*_STORAGE, "broker") if self.mode == "stream" else _STORAGE
        self.operation("start", *roles, timeout=240)
        deadline = monotonic() + 210
        while (now := monotonic()) < deadline:
            self.docker.deadline = min(now + 35, deadline)
            rows = ownership.listed_services(
                self.docker, self.owned.args, self.owned.env
            )
            if _dependencies_ready(rows, set(roles)):
                return
            sleep(max(0, min(1, deadline - monotonic())))
        raise PreflightError(
            "recovery-storage",
            "The selected private storage dependencies did not become healthy.",
        )

    def stop_dependencies(self) -> None:
        roles = (*_STORAGE, "broker") if self.mode == "stream" else _STORAGE
        self.operation("stop", "--timeout", "30", *roles, timeout=140)
        if self.mode == "stream":
            row = next(
                row
                for row in ownership.listed_services(
                    self.docker, self.owned.args, self.owned.env
                )
                if row["Service"] == "broker"
            )
            if row["State"] != "exited" or row["ExitCode"] != 0:
                raise PreflightError(
                    "recovery-broker", "The single broker did not stop cleanly."
                )

    def replica_ids(self) -> dict[str, str]:
        """Associate all three live logical replicas with actual private endpoints."""
        self.docker.deadline = monotonic() + 35
        addresses = self._storage_addresses()
        text = self.docker.call(
            *self.owned.args,
            "exec",
            "-T",
            "db1",
            "nodetool",
            "status",
            env=self.owned.env,
        )
        return _ring_ids(text, addresses)

    def _storage_addresses(self) -> dict[str, str]:
        addresses: dict[str, str] = {}
        for row in ownership.listed_services(
            self.docker, self.owned.args, self.owned.env
        ):
            if row["Service"] not in _STORAGE:
                continue
            address = self.docker.call(
                "container",
                "inspect",
                "--format",
                '{{with index .NetworkSettings.Networks "'
                + self.project
                + '_storage"}}{{.IPAddress}}{{end}}',
                row["ID"],
            )
            if not address or address in addresses:
                raise ValueError
            addresses[address] = row["Service"]
        return addresses

    def probe(self, action: str, data: object = None) -> dict[str, object]:
        """Invoke only the bounded read or import helper from a fixed stock service."""
        service = "producer" if action == "outbox" else self.service
        cmd = [
            *self.owned.args,
            "run",
            "--rm",
            "--no-deps",
            "-T",
            "--entrypoint",
            PYTHON,
            service,
            "-m",
            "tachyron.remote.recovery",
            self.mode,
            action,
        ]
        with TemporaryFile() as source, TemporaryFile() as destination:
            if data is not None:
                contents = encode(data)
                if len(contents) > MAX_CHECKPOINT:
                    raise ValueError
                source.write(contents)
                source.seek(0)
            binary = cast("BinaryIO", destination)
            docker_operation(
                self.docker,
                cmd,
                env=self.owned.env,
                timeout=150,
                source=cast("BinaryIO", source),
                destination=binary,
            )
            hash_stream(binary, MAX_CHECKPOINT)
            result: object = json.load(
                destination, object_pairs_hook=private.unique_members
            )
            if not isinstance(result, dict):
                raise TypeError
            return cast("dict[str, object]", result)

    def volume(self, role: str) -> str:
        name = f"{self.project}_{role}"
        if name not in ownership.expected_names(self.owned.model, "volumes"):
            raise ValueError
        return name


def _ring_ids(text: str, addresses: dict[str, str]) -> dict[str, str]:
    nodes: dict[str, str] = {}
    for line in text.splitlines():
        fields = line.split()
        if not fields or fields[0] not in {
            "UN",
            "DN",
            "UJ",
            "DJ",
            "UL",
            "DL",
            "UM",
            "DM",
        }:
            continue
        if len(fields) < 6 or fields[0] != "UN" or fields[1] not in addresses:
            raise PreflightError(
                "recovery-cassandra",
                "All three owned Cassandra replicas must be Up/Normal.",
            )
        nodes[addresses[fields[1]]] = str(UUID(fields[-2]))
    if set(nodes) != set(_STORAGE) or len(set(nodes.values())) != 3:
        raise PreflightError(
            "recovery-cassandra",
            "Cassandra does not report the exact three-node roster.",
        )
    return nodes


def _dependencies_ready(rows: list[Model], roles: set[str]) -> bool:
    if any(
        row["Service"] not in roles and row["State"] not in {"created", "exited"}
        for row in rows
    ):
        raise PreflightError(
            "recovery-quiescence",
            "An application service started during the offline recovery operation.",
        )
    selected = {row["Service"]: row for row in rows if row["Service"] in roles}
    if selected.keys() != roles or any(
        ownership.startup_failed(row) for row in selected.values()
    ):
        raise PreflightError(
            "recovery-storage",
            "A selected private storage service is missing or failed.",
        )
    return all(
        row["State"] == "running" and row["Health"] == "healthy"
        for row in selected.values()
    )
