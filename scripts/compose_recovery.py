# Copyright (c) 2026 Hans Valerie
"""Capture, retire, restore and activate an owned offline distributed deployment."""

import argparse
import json
import os
import platform
from collections.abc import Sequence
from dataclasses import replace
from pathlib import Path
from time import monotonic
from typing import cast
from uuid import UUID, uuid4

from scripts import backup_archive as private
from scripts import deployment_ownership as ownership
from scripts import recovery_archive as volume
from scripts import recovery_authority as custody
from scripts.compose_backup import docker_operation
from scripts.compose_launch import (
    check_resume,
    resolve_selection,
    startup_lock,
    verify_selection,
)
from scripts.compose_preflight import (
    PROJECT,
    ROOT,
    PreflightError,
    Selection,
    UsageError,
    deployment_selection,
    docker_client,
    report,
)
from scripts.deployment_config import prepare, verify_bundle
from scripts.preflight_project import inventory
from scripts.recovery_archive import Archive
from scripts.recovery_authority import Recovery
from scripts.recovery_site import Site


def invalid(message: str) -> PreflightError:
    return PreflightError("recovery-authority", message)


def receipt_path(name: str) -> Path:
    return ownership.receipt_path(name)


def site_for(
    plan: Selection, record: ownership.Ownership | None, *, fresh: bool = False
) -> Site:
    docker = docker_client()
    if fresh:
        return Site(
            resolve_selection(docker, plan, {"selection": "", "resources": None})
        )
    if record is None or record["resources"] is None:
        raise invalid("A completed raw launcher ownership receipt is required.")
    return Site(verify_selection(docker, plan, record))


def require_source(site: Site, state: Recovery) -> ownership.Observation:
    record = site.owned.receipt
    if (
        state.mode != site.mode
        or state.source != site.project
        or site.engine() != state.engine
        or record != {"selection": state.selection, "resources": state.resources}
    ):
        raise invalid(
            "The source selection, engine, or original ownership receipt changed."
        )
    return site.stopped()


def require_cut(logical: dict[str, object], broker: dict[str, object]) -> None:
    """Require every retained record below the ACK floor to have authoritative terminal state."""
    floor = cast("dict[str, int] | None", broker["ack_floor"])
    confirmed = {
        item["batch_id"] for item in cast("list[dict[str, str]]", logical["batches"])
    }
    for record in cast("list[dict[str, int | str]]", broker["records"]):
        if (
            floor
            and cast("int", record["seq"]) <= floor["stream_seq"]
            and record["event"] not in confirmed
        ):
            raise invalid(
                "An acknowledged broker record lacks an authoritative terminal workload."
            )


def checkpoint(site: Site) -> dict[str, object]:
    """Read one stable cut while only private storage dependencies are up."""
    site.stopped()
    try:
        site.start_dependencies()
        replicas = site.replica_ids()
        logical = site.probe("capture")
        cut: dict[str, object] = {"replicas": replicas, "logical": logical}
        if site.mode == "stream":
            broker = site.probe("broker")
            require_cut(logical, broker)
            cut.update(broker=broker, outbox=site.probe("outbox", broker))
            if site.probe("broker") != broker:
                raise invalid("Broker checkpoint changed after quiescence.")
        if site.probe("capture") != logical:
            raise invalid("Cassandra authority changed after quiescence.")
        return cut
    finally:
        site.stop_dependencies()
        site.stopped()


def begin_capture(site: Site, destination: str) -> Recovery:
    source = receipt_path(site.project)
    ownership.require_no_renewal(source)
    ownership.require_no_rotation(source)
    current = site.stopped()
    pending = custody.read_source(source)
    if pending is not None:
        if pending.phase != "capturing" or destination != pending.destination:
            raise invalid("The source already has a protected recovery operation.")
        require_source(site, pending)
        return pending
    ownership.require_recovery_authority(source)
    target = receipt_path(destination)
    ownership.require_no_transition(target)
    if ownership.read_receipt(target) is not None or any(
        ownership.scoped_states(site.docker, destination)
    ):
        raise invalid(
            "The selected destination already has launcher or Docker resources."
        )
    pending = Recovery(
        uuid4().hex,
        site.mode,
        site.engine(),
        site.project,
        destination,
        site.selected(),
        current.resources,
    )
    pending.write(source.parent, exclusive=True)
    return pending


def capture(plan: Selection, path: Path, destination: str) -> None:
    site = site_for(plan, ownership.read_receipt(receipt_path(plan.project)))
    pending = begin_capture(site, destination)
    cut = checkpoint(site)
    current = require_source(site, pending)
    images = site.images()
    compatibility = site.compatibility()
    private.create_archive(path)
    parts = {
        role: volume.capture_part(
            site.docker, images[site.service], site.volume(role), path / f"{role}.tar"
        )
        for role in volume.roles(site.mode)
    }
    with volume.create_private(path / volume.CHECKPOINT) as output:
        output.write(volume.encode(cut))
        output.flush()
        os.fsync(output.fileno())
    with private.open_private(path / volume.CHECKPOINT) as (stream, _):
        parts["checkpoint"] = volume.hash_stream(stream, volume.MAX_CHECKPOINT)
    if (
        require_source(site, pending).containers != current.containers
        or site.images() != images
    ):
        raise invalid("Source resources changed during archive capture.")
    if site.compatibility() != compatibility or site.selected() != pending.selection:
        raise invalid("The source runtime or selection changed during capture.")
    digest = volume.publish_archive(
        path,
        {
            "version": 1,
            "operation": pending.operation,
            "mode": pending.mode,
            "engine": pending.engine,
            "source": pending.source,
            "destination": pending.destination,
            "compatibility": compatibility,
            "images": images,
            "source_containers": sorted(current.containers),
            "parts": volume.parts_json(parts),
        },
    )
    with volume.checked(path, digest):
        pass
    replace(pending, phase="captured", manifest=digest).write(
        receipt_path(plan.project).parent
    )
    report(
        "PASS",
        "recovery-captured",
        "Offline archive verified. Source startup remains held until retirement.",
    )
    report("PASS", "recovery-manifest-sha256", digest)


def bind_archive(state: Recovery, archive: Archive) -> None:
    expected = {
        "operation": state.operation,
        "mode": state.mode,
        "engine": state.engine,
        "source": state.source,
        "destination": state.destination,
    }
    if (
        not all(archive.metadata.get(key) == value for key, value in expected.items())
        or archive.digest != state.manifest
    ):
        raise invalid("The archive and protected source release do not correspond.")


def verify_retirement(site: Site, archive: Archive) -> None:
    """Reject a source whose exact original scope might be running or restartable."""
    source = cast("str", archive.metadata["source"])
    expected = cast("list[str]", archive.metadata["source_containers"])
    if (
        not expected
        or len(expected) > 12
        or not all(ownership.CONTAINER_ID.fullmatch(item) for item in expected)
    ):
        raise ValueError
    site.docker.deadline = monotonic() + 35
    actual = site.docker.call(
        "container",
        "ls",
        "-aq",
        "--no-trunc",
        "--filter",
        f"label=com.docker.compose.project={source}",
    ).splitlines()
    if sorted(actual) != sorted(expected):
        raise invalid("The retired source container roster changed.")
    rows = site.docker.call(
        "container",
        "inspect",
        "--format",
        "[{{json .State.Status}},{{json .HostConfig.RestartPolicy.Name}}]",
        *expected,
    ).splitlines()
    if len(rows) != len(expected) or any(
        (value := json.loads(row))[0] not in {"exited", "created"} or value[1] != "no"
        for row in rows
    ):
        raise invalid("The source is running, restartable, or unverified.")


def retire(plan: Selection, path: Path) -> None:
    receipt = receipt_path(plan.project)
    state = custody.read_source(receipt)
    if state is None or state.phase not in {"captured", "retiring", "retired"}:
        raise invalid("The source needs a verified captured archive before retirement.")
    site = site_for(plan, ownership.read_receipt(receipt))
    with volume.checked(path, state.manifest) as archive:
        bind_archive(state, archive)
        current = require_source(site, state)
        if sorted(current.containers) != archive.metadata["source_containers"]:
            raise invalid("Source container identities differ from the sealed archive.")
        if state.phase != "retired":
            replace(state, phase="retiring").write(receipt.parent)
            docker_operation(
                site.docker,
                ["container", "update", "--restart=no", *sorted(current.containers)],
                timeout=35,
            )
            verify_retirement(site, archive)
            replace(state, phase="retired").write(receipt.parent)
        else:
            verify_retirement(site, archive)
    report(
        "PASS",
        "recovery-retired",
        "Source lifecycle is retired. Its original data and containers were retained.",
    )


def source_release(project: str, path: Path) -> Recovery:
    # Use the protected source record, not the archive, to grant permission.
    with volume.checked(path) as archive:
        source = archive.metadata.get("source")
        if not isinstance(source, str) or not PROJECT.fullmatch(source):
            raise ValueError
        state = custody.read_source(receipt_path(source))
        if state is None or state.destination != project:
            raise invalid("No source release authorizes this destination.")
        bind_archive(state, archive)
        return state


def compatible(site: Site, state: Recovery, archive: Archive) -> None:
    if (
        site.engine() != state.engine
        or site.compatibility() != archive.metadata["compatibility"]
        or site.mode != state.mode
    ):
        raise invalid(
            "The archive requires the original Linux engine, revision, runtime, and stock profile."
        )
    verify_retirement(site, archive)


def prepare_target(plan: Selection, root: Path, source: Path, archive: Archive) -> None:
    if not root.exists():
        identity = None
        if plan.mode == "batch":
            logical = cast(
                "dict[str, list[dict[str, str]]]", archive.checkpoint["logical"]
            )
            identity = str(UUID(logical["batches"][0]["batch_id"]))
        prepare(root, plan, source, batch_identity=identity)
    verify_bundle(root, plan)


def create_target(site: Site, state: Recovery, archive: Archive) -> Recovery:
    receipt = receipt_path(site.project)
    status, _ = inventory(
        site.docker.call, site.project, ROOT, site.owned.plan.files, site.owned.model
    )
    if status != "clear":
        raise invalid("The destination has an incomplete or conflicting resource set.")
    images = cast("dict[str, str]", archive.metadata["images"])
    site.stage_images(images)
    site.operation("create", "--no-build", "--no-recreate", "--pull", "never")
    current = site.stopped(bound=False)
    if site.images() != images or site.selected() != state.target_selection:
        raise invalid(
            "Prepared destination resources differ from the approved restore selection."
        )
    bound = replace(state, target_resources=current.resources)
    bound.write(receipt.parent)
    return bound


def import_checkpoint(site: Site, archive: Archive) -> None:
    checkpoint_data = archive.checkpoint
    try:
        site.start_dependencies()
        new_ids = set(site.replica_ids().values())
        original_ids = set(cast("dict[str, str]", checkpoint_data["replicas"]).values())
        if len(original_ids) != 3 or not new_ids.isdisjoint(original_ids):
            raise invalid(
                "Destination Cassandra must be a fresh independent replica roster."
            )
        if (
            site.probe("restore", checkpoint_data["logical"])
            != checkpoint_data["logical"]
        ):
            raise invalid(
                "Imported Cassandra state differs from the captured serial roster."
            )
        if site.mode == "stream":
            broker = site.probe("broker")
            if (
                broker != checkpoint_data["broker"]
                or site.probe("outbox", broker) != checkpoint_data["outbox"]
            ):
                raise invalid(
                    "Restored JetStream checkpoint or outbox differs from the archive."
                )
    finally:
        site.stop_dependencies()


def restore_bytes(site: Site, state: Recovery, archive: Archive) -> None:
    images = cast("dict[str, str]", archive.metadata["images"])
    current = site.stopped(bound=False)
    if current.resources != state.target_resources or site.images() != images:
        raise invalid(
            "Prepared destination no longer matches the pending resource receipt."
        )
    for role, stream in archive.slots.items():
        name = site.volume(role)
        volume.transfer(site.docker, images[site.service], name, stream, writing=True)
        volume.prove_part(site.docker, images[site.service], name, archive.parts[role])
    import_checkpoint(site, archive)
    if (
        site.stopped(bound=False).resources != current.resources
        or site.selected() != state.target_selection
    ):
        raise invalid("Target selection or resources changed during restore.")
    if state.target_selection is None:
        raise ValueError
    ownership.complete(
        receipt_path(site.project), state.target_selection, current.resources
    )


def discard_exact_target(site: Site, state: Recovery) -> Recovery:
    """Explicitly discard a bound incomplete target, retaining its authority hold."""
    if site.observe(bound=False).resources != state.target_resources:
        raise invalid("Cannot stop unverified partial destination resources.")
    site.operation("stop", "--timeout", "30", timeout=140)
    if site.stopped(bound=False).resources != state.target_resources:
        raise invalid("Cannot discard unverified partial destination resources.")
    names = ownership.expected_names(site.owned.model, "volumes")
    before = ownership.volume_fingerprints(site.docker, names)
    site.operation("down", "--timeout", "20", timeout=150)
    if ownership.volume_fingerprints(site.docker, names) != before:
        raise invalid("Partial destination volumes changed during disposal.")
    docker_operation(site.docker, ["volume", "rm", *sorted(names)], timeout=35)
    if any(ownership.scoped_states(site.docker, site.project)):
        raise invalid("The scoped partial destination did not dispose cleanly.")
    result = replace(state, target_resources=None)
    result.write(receipt_path(site.project).parent)
    return result


def restore_target(
    plan: Selection, root: Path, source: Path, path: Path, discard: bool
) -> None:
    state = source_release(plan.project, path)
    receipt = receipt_path(plan.project)
    if state.phase not in {"retired", "restoring", "ready"}:
        raise invalid("The source is not retired and eligible for this restore.")
    ownership.require_no_rotation(receipt)
    ownership.require_no_renewal(receipt)
    target = destination_receipt(receipt, state)
    with volume.checked(path, state.manifest) as archive:
        prepare_target(plan, root, source, archive)
        site = site_for(plan, None, fresh=True)
        compatible(site, state, archive)
        check_resume(site.docker, plan, site.owned.settings, site.owned.model)
        state = bind_restore(site, receipt, state, target)
        if target is not None and target["resources"] is not None:
            activate(plan, path, prepare_only=True)
            return
        state = clear_interrupted_target(site, state, discard)
        state = create_target(site, state, archive)
        restore_bytes(site, state, archive)
        replace(state, phase="ready").write(receipt.parent)
    report(
        "PASS",
        "recovery-ready",
        "The stopped destination is verified. Explicit activation is required.",
    )


def destination_receipt(receipt: Path, state: Recovery) -> ownership.Ownership | None:
    target = ownership.read_receipt(receipt)
    if state.phase == "ready" and (
        target is None or target["resources"] != state.target_resources
    ):
        raise invalid("The verified destination receipt is missing or changed.")
    if custody.read_source(receipt) is not None or (
        target is not None and custody.read_target(receipt) != state
    ):
        raise invalid("The destination already has unrelated ownership evidence.")
    return target


def bind_restore(
    site: Site, receipt: Path, state: Recovery, target: ownership.Ownership | None
) -> Recovery:
    selection = site.selected()
    if state.target_selection not in {None, selection}:
        raise invalid("The destination configuration does not match the bound restore.")
    if target is not None and (
        target["selection"] != selection
        or target["resources"] not in {None, state.target_resources}
    ):
        raise invalid("The pending destination receipt changed.")
    custody.bind_target(receipt, state)
    if state.phase == "retired":
        state = replace(state, phase="restoring", target_selection=selection)
        state.write(receipt.parent)
    if target is None:
        ownership.reserve(receipt, selection)
    return state


def clear_interrupted_target(site: Site, state: Recovery, discard: bool) -> Recovery:
    if state.target_resources is None:
        return state
    if not discard:
        raise invalid(
            "Restore is pending. Inspect it before using --discard-partial on the exact owned target."
        )
    return discard_exact_target(site, state)


def activate(plan: Selection, path: Path, *, prepare_only: bool = False) -> None:
    receipt = receipt_path(plan.project)
    state = custody.read_target(receipt)
    ordinary = ownership.read_receipt(receipt)
    if (
        state is None
        or state.phase not in {"restoring", "ready", "active"}
        or ordinary
        != {"selection": state.target_selection, "resources": state.target_resources}
        or state.target_resources is None
    ):
        raise invalid("A completed and verified destination restore is required.")
    site = site_for(plan, ordinary)
    with volume.checked(path, state.manifest) as archive:
        bind_archive(state, archive)
        compatible(site, state, archive)
        site.stopped()
        if site.images() != archive.metadata["images"]:
            raise invalid("The destination runtime images changed.")
        if state.phase == "restoring":
            # Complete receipt is written only after copy, imports and verification.
            state = replace(state, phase="ready")
            state.write(receipt.parent)
        if not prepare_only and state.phase == "ready":
            replace(state, phase="active").write(receipt.parent)
    if not prepare_only:
        report(
            "PASS",
            "recovery-active",
            "Destination activation is committed. It remains stopped until explicit resume.",
        )


def execute(argv: Sequence[str]) -> None:
    """Dispatch one Linux-only raw recovery operation under the launcher lock."""
    parser = argparse.ArgumentParser(
        description=__doc__, exit_on_error=False, allow_abbrev=False
    )
    parser.add_argument(
        "action",
        choices=(
            "capture-distributed",
            "retire-distributed",
            "restore-distributed",
            "activate-distributed",
        ),
    )
    parser.add_argument("--mode", choices=("batch", "stream"), required=True)
    parser.add_argument("--project", required=True)
    parser.add_argument("--config-dir", required=True, type=Path)
    parser.add_argument("--archive", required=True, type=Path)
    parser.add_argument("--destination")
    parser.add_argument("--input", type=Path)
    parser.add_argument("--discard-partial", action="store_true")
    args = parser.parse_args(argv)
    if platform.system() != "Linux":
        raise PreflightError(
            "recovery-platform",
            "Distributed recovery is qualified on native Linux x64 only.",
        )
    creating = args.action == "restore-distributed"
    capturing = args.action == "capture-distributed"
    if (
        capturing != (args.destination is not None)
        or (
            capturing
            and (
                args.destination == args.project
                or not PROJECT.fullmatch(args.destination)
            )
        )
        or creating != (args.input is not None)
        or (args.discard_partial and not creating)
    ):
        raise UsageError
    plan = replace(
        deployment_selection(
            args.mode,
            args.project,
            False,
            False,
            False,
            args.config_dir / "compose.env",
        ),
        raw_owned=True,
    )
    path = private.archive_path(args.archive)
    with startup_lock():
        if creating:
            restore_target(
                plan, args.config_dir, args.input, path, args.discard_partial
            )
        else:
            verify_bundle(args.config_dir, plan)
            if capturing:
                capture(plan, path, args.destination)
            elif args.action == "retire-distributed":
                retire(plan, path)
            else:
                activate(plan, path)
