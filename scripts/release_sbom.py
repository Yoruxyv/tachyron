# Copyright (c) 2026 Hans Valerie
"""Write a verified CycloneDX inventory for one staged Tachyron artifact."""

import argparse
import hashlib
import json
import os
import platform
import shutil
import stat
import subprocess
import sys
import tarfile
import zipfile
from dataclasses import dataclass
from importlib.metadata import version as installed_version
from pathlib import Path
from tempfile import NamedTemporaryFile, TemporaryDirectory
from typing import Any

from cyclonedx.schema import SchemaVersion
from cyclonedx.validation.json import JsonValidator

if __package__ in {None, ""}:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from scripts.release_sbom_archives import (
    archive_inventory,
    dashboard_inventory,
    sha256_hash,
)
from scripts.release_sbom_image import image_inventory

SPEC_VERSION = "1.6"
GENERATOR_VERSION = "2"
COVERAGE = {
    "package": "Python distribution metadata; reconcile separately installed direct and transitive dependencies and any native or vendored code",
    "dashboard": "Emitted JS notices and embedded CSS/helper identities; reconcile shipped chunks, public assets, fonts and unreported code",
    "source": "Regular archive files; reconcile vendored components and dependency inputs separately from installed runtime packages",
    "image": "Squashed filesystem; reconcile native, statically linked, vendored, inherited and hidden-layer components separately",
}


def file_state(path: Path) -> tuple[int, int, int, int, int]:
    """Read the filesystem identity and reject non-file inputs."""
    info = path.stat()
    if not stat.S_ISREG(info.st_mode):
        raise ValueError(f"Expected a regular file: {path.name}")
    return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns


def file_digest(path: Path) -> str:
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


@dataclass(frozen=True)
class Snapshot:
    """Record an input and the exact copy passed to inventory readers."""

    source: Path
    copy: Path
    digest: str
    state: tuple[int, int, int, int, int]

    @classmethod
    def capture(cls, source: Path, copy: Path) -> "Snapshot":
        state = file_state(source)
        shutil.copyfile(source, copy)
        if file_state(source) != state:
            raise ValueError(f"Input changed while being copied: {source.name}")
        return cls(source, copy, file_digest(copy), state)

    def verify(self) -> None:
        if file_state(self.source) != self.state or (
            file_digest(self.source) != self.digest
            or file_state(self.source) != self.state
            or file_digest(self.copy) != self.digest
        ):
            raise ValueError(
                f"Input changed during inventory generation: {self.source.name}"
            )


def property_of(name: str, value: str) -> dict[str, str]:
    return {"name": f"tachyron:{name}", "value": value}


def build_inventory(
    kind: str,
    artifact: Snapshot,
    lockfile: Snapshot | None,
    version: str | None,
    syft: str,
) -> dict[str, Any]:
    """Dispatch by artifact kind and preserve validated scanner inventory."""
    if kind == "image":
        return image_document(artifact.copy, syft)
    if kind == "dashboard":
        component, components = dashboard_document_parts(artifact, lockfile, version)
    else:
        component, components = archive_inventory(kind, artifact.copy, version)
    return {
        "bomFormat": "CycloneDX",
        "specVersion": SPEC_VERSION,
        "version": 1,
        "metadata": {"component": component},
        "components": components,
    }


def image_document(artifact: Path, syft: str) -> dict[str, Any]:
    bom, manifest_digest, scanner_version = image_inventory(artifact, syft)
    validate_document(bom)
    component = bom["metadata"]["component"]
    component.setdefault("properties", []).append(
        property_of("oci-manifest-digest", manifest_digest)
    )
    bom["metadata"].setdefault("properties", []).append(
        property_of("syft-version", scanner_version)
    )
    return bom


def dashboard_document_parts(
    artifact: Snapshot, lockfile: Snapshot | None, version: str | None
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    if lockfile is None:
        raise ValueError("A dashboard inventory requires its npm lockfile")
    component: dict[str, Any] = {
        "type": "application",
        "name": "tachyron-web",
        "version": version,
        "properties": [property_of("npm-lockfile-sha256", lockfile.digest)],
    }
    return component, dashboard_inventory(artifact.copy, lockfile.copy)


def validate_document(bom: dict[str, Any]) -> str:
    """Serialize and validate against the offline official CycloneDX schema."""
    if bom.get("specVersion") != SPEC_VERSION:
        raise ValueError(f"Expected a CycloneDX {SPEC_VERSION} document")
    data = json.dumps(bom, indent=2, allow_nan=False) + "\n"
    if JsonValidator(SchemaVersion.V1_6).validate_str(data) is not None:
        raise ValueError(f"Inventory failed CycloneDX {SPEC_VERSION} schema validation")
    return data


def bind_artifact(bom: dict[str, Any], kind: str, artifact: Snapshot) -> None:
    metadata = bom["metadata"]
    component = metadata["component"]
    component["hashes"] = sha256_hash(artifact.digest)
    component.setdefault("properties", []).append(
        property_of("artifact-filename", artifact.source.name)
    )
    metadata.setdefault("properties", []).extend(
        [
            property_of("inventory-coverage", COVERAGE[kind]),
            property_of("release-sbom-version", GENERATOR_VERSION),
            property_of("python-version", platform.python_version()),
            property_of(
                "cyclonedx-python-lib-version",
                installed_version("cyclonedx-python-lib"),
            ),
            property_of("jsonschema-version", installed_version("jsonschema")),
        ]
    )


def publish(
    output: Path, data: str, artifact: Snapshot, lockfile: Snapshot | None
) -> None:
    """Replace a sidecar only after checks, using a sibling temporary file."""
    temporary: Path | None = None
    try:
        with NamedTemporaryFile(
            mode="w", encoding="utf-8", newline="\n", dir=output.parent, delete=False
        ) as stream:
            temporary = Path(stream.name)
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        if lockfile is not None:
            lockfile.verify()
        artifact.verify()
        temporary.replace(output)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


def generate(
    kind: str,
    artifact: Path,
    *,
    version: str | None = None,
    lockfile: Path = Path("apps/web/package-lock.json"),
    syft: str = "syft",
    output: Path | None = None,
) -> Path:
    """Generate one sidecar, keeping artifacts and lockfiles read-only."""
    artifact = artifact.resolve(strict=True)
    output = output or artifact.with_name(f"{artifact.name}.cdx.json")
    inputs = {artifact}
    if kind == "dashboard":
        lockfile = lockfile.resolve(strict=True)
        inputs.add(lockfile)
    if output.resolve() in inputs:
        raise ValueError("Sidecar output must be separate from the inventory inputs")
    if kind in {"dashboard", "source"} and not version:
        raise ValueError("--version is required for dashboard and source archives")

    with TemporaryDirectory(prefix="tachyron-sbom-") as directory:
        root = Path(directory)
        artifact_root = root / "artifact"
        artifact_root.mkdir()
        subject = Snapshot.capture(artifact, artifact_root / artifact.name)
        lock = (
            Snapshot.capture(lockfile, root / "lockfile.json")
            if kind == "dashboard"
            else None
        )
        bom = build_inventory(kind, subject, lock, version, syft)
        bind_artifact(bom, kind, subject)
        publish(output, validate_document(bom), subject, lock)
    return output


def main() -> None:
    """Parse inputs and report failures without printing unchecked scanner data."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("kind", choices=tuple(COVERAGE))
    parser.add_argument("artifact", type=Path)
    parser.add_argument(
        "--version", help="Release version for a dashboard or source archive"
    )
    parser.add_argument(
        "--lockfile", type=Path, default=Path("apps/web/package-lock.json")
    )
    parser.add_argument("--syft", default="syft")
    parser.add_argument(
        "--output", type=Path, help="Sidecar path outside sealed staging"
    )
    args = parser.parse_args()
    try:
        generate(
            args.kind,
            args.artifact,
            version=args.version,
            lockfile=args.lockfile,
            syft=args.syft,
            output=args.output,
        )
    except (
        OSError,
        ValueError,
        TypeError,
        EOFError,
        tarfile.TarError,
        zipfile.BadZipFile,
        subprocess.SubprocessError,
    ) as error:
        parser.exit(1, f"SBOM generation failed: {error}\n")


if __name__ == "__main__":
    main()
