# Copyright (c) 2026 Hans Valerie
"""Verify the OCI objects underpinning a Syft filesystem inventory."""

import hashlib
import os
import re
import subprocess
import tarfile
from pathlib import Path, PurePosixPath
from typing import Any, cast

from scripts.release_sbom_archives import (
    hash_stream,
    json_object,
    object_fields,
    one_member,
    read_metadata,
    tar_stream,
)

MANIFEST_TYPE = "application/vnd.oci.image.manifest.v1+json"
CONFIG_TYPE = "application/vnd.oci.image.config.v1+json"
LAYER_TYPES = {
    "application/vnd.oci.image.layer.v1.tar",
    "application/vnd.oci.image.layer.v1.tar+gzip",
    "application/vnd.oci.image.layer.v1.tar+zstd",
}
DIGEST = re.compile(r"sha256:[a-f0-9]{64}")


def member_map(archive: tarfile.TarFile) -> dict[str, tarfile.TarInfo]:
    members: dict[str, tarfile.TarInfo] = {}
    for member in archive:
        path = PurePosixPath(member.name)
        if path.is_absolute() or ".." in path.parts or "\\" in member.name:
            raise ValueError("Invalid OCI archive member path")
        name = path.as_posix()
        if name in members:
            raise ValueError("Duplicate OCI archive member")
        members[name] = member
    return members


def descriptor_blob(
    members: dict[str, tarfile.TarInfo], descriptor: Any, media_types: set[str]
) -> tuple[str, tarfile.TarInfo]:
    fields = object_fields(descriptor, "OCI descriptor")
    digest = fields.get("digest")
    size = fields.get("size")
    media_type = fields.get("mediaType")
    if not isinstance(digest, str) or not DIGEST.fullmatch(digest):
        raise ValueError("Expected a SHA-256 OCI descriptor digest")
    if type(size) is not int or size < 0:
        raise ValueError("Invalid OCI descriptor size")
    if not isinstance(media_type, str) or media_type not in media_types:
        raise ValueError("Unsupported OCI descriptor media type")
    member = members.get(f"blobs/sha256/{digest.removeprefix('sha256:')}")
    if member is None or not member.isfile() or member.size != size:
        raise ValueError("Missing OCI blob or descriptor size mismatch")
    return digest, member


def verified_json_blob(
    archive: tarfile.TarFile,
    members: dict[str, tarfile.TarInfo],
    descriptor: Any,
    media_type: str,
) -> tuple[str, dict[str, Any]]:
    digest, member = descriptor_blob(members, descriptor, {media_type})
    data = read_metadata(tar_stream(archive, member))
    if "sha256:" + hashlib.sha256(data).hexdigest() != digest:
        raise ValueError("OCI JSON blob digest mismatch")
    return digest, json_object(data, "OCI blob")


def verify_config(config: dict[str, Any], layer_count: int) -> None:
    rootfs = object_fields(config.get("rootfs"), "OCI config rootfs")
    diff_ids = rootfs.get("diff_ids")
    if rootfs.get("type") != "layers" or not isinstance(diff_ids, list):
        raise ValueError("Invalid OCI rootfs layer metadata")
    digests = cast("list[object]", diff_ids)
    if len(digests) != layer_count or not all(
        isinstance(digest, str) and DIGEST.fullmatch(digest) for digest in digests
    ):
        raise ValueError("OCI config diff IDs do not describe the manifest layers")


def manifest_digest(artifact: Path) -> str:
    """Verify the single manifest, config and compressed layer descriptors."""
    with tarfile.open(artifact) as archive:
        members = member_map(archive)
        index_member = members.get("index.json")
        if index_member is None:
            raise ValueError("OCI archive is missing index.json")
        index = json_object(
            read_metadata(tar_stream(archive, index_member)), "OCI index"
        )
        descriptors = index.get("manifests")
        if index.get("schemaVersion") != 2 or not isinstance(descriptors, list):
            raise ValueError("Expected an OCI image index")
        descriptor = one_member(
            cast("list[object]", descriptors), "OCI platform manifest"
        )
        digest, manifest = verified_json_blob(
            archive, members, descriptor, MANIFEST_TYPE
        )
        layers = manifest.get("layers")
        if manifest.get("schemaVersion") != 2 or not isinstance(layers, list):
            raise ValueError("Expected a verified single-platform OCI image manifest")
        _, config = verified_json_blob(
            archive, members, manifest.get("config"), CONFIG_TYPE
        )
        layer_refs = cast("list[object]", layers)
        verify_config(config, len(layer_refs))
        for layer in layer_refs:
            layer_digest, member = descriptor_blob(members, layer, LAYER_TYPES)
            with tar_stream(archive, member) as stream:
                if "sha256:" + hash_stream(stream) != layer_digest:
                    raise ValueError("OCI layer blob digest mismatch")
    return digest


def syft_output(syft: str, arguments: list[str], label: str) -> dict[str, Any]:
    try:
        result = subprocess.run(  # noqa: S603 -- Operator-selected scanner with fixed arguments.
            [syft, *arguments],
            check=True,
            capture_output=True,
            encoding="utf-8",
            env={**os.environ, "SYFT_CHECK_FOR_APP_UPDATE": "false"},
            timeout=900,
        )
    except (OSError, subprocess.SubprocessError) as error:
        raise ValueError(f"Syft {label} failed") from error
    try:
        return json_object(result.stdout, f"Syft {label}")
    except (ValueError, TypeError) as error:
        raise ValueError(f"Malformed Syft {label} output") from error


def image_inventory(artifact: Path, syft: str) -> tuple[dict[str, Any], str, str]:
    """Scan the verified archive snapshot and report the actual scanner version."""
    digest = manifest_digest(artifact)
    version = syft_output(syft, ["version", "-o", "json"], "version").get("version")
    if not isinstance(version, str) or not version.strip():
        raise ValueError("Missing version in Syft output")
    bom = syft_output(
        syft,
        [
            "scan",
            f"oci-archive:{artifact}",
            "--source-name",
            artifact.name,
            "--scope",
            "squashed",
            "-o",
            "cyclonedx-json@1.6",
        ],
        "scan",
    )
    metadata = object_fields(bom.get("metadata"), "Syft inventory metadata")
    object_fields(metadata.get("component"), "Syft inventory root component")
    components = bom.get("components")
    if not isinstance(components, list) or not components:
        raise ValueError("Syft returned an empty or malformed image inventory")
    return bom, digest, version
