# Copyright (c) 2026 Hans Valerie
"""Write a CycloneDX inventory for one staged Tachyron release artifact."""

import argparse
import hashlib
import json
import re
import subprocess
import tarfile
import zipfile
from email import policy
from email.parser import BytesParser
from pathlib import Path
from typing import Any


def read_member(archive: tarfile.TarFile, name: str) -> bytes:
    """Read a regular archive member without extracting it to disk."""
    member = archive.getmember(name)
    if not member.isfile():
        raise ValueError(f"Not a regular archive member: {name}")
    stream = archive.extractfile(member)
    if stream is None:
        raise ValueError(f"Missing archive contents: {name}")
    with stream:
        return stream.read()


def package_inventory(artifact: Path) -> dict[str, Any]:
    """Read the distribution metadata shipped inside the wheel or sdist."""
    if artifact.suffix == ".whl":
        with zipfile.ZipFile(artifact) as archive:
            (member,) = [
                name
                for name in archive.namelist()
                if name.endswith(".dist-info/METADATA") and name.count("/") == 1
            ]
            raw = archive.read(member)
    else:
        with tarfile.open(artifact) as archive:
            (member,) = [
                item
                for item in archive.getmembers()
                if item.name.endswith("/PKG-INFO") and item.name.count("/") == 1
            ]
            raw = read_member(archive, member.name)
    metadata = BytesParser(policy=policy.default).parsebytes(raw)
    return {
        "type": "library",
        "name": metadata["Name"],
        "version": metadata["Version"],
        "properties": [
            {"name": "tachyron:declared-requirement", "value": value}
            for value in metadata.get_all("Requires-Dist", [])
        ],
    }


def dashboard_inventory(artifact: Path, lockfile: Path) -> list[dict[str, str]]:
    """Reconcile emitted bundle notices and embedded tooling with locked inputs."""
    lock = json.loads(lockfile.read_text(encoding="utf-8"))
    locked = {
        (location.rsplit("node_modules/", 1)[-1], package["version"])
        for location, package in lock["packages"].items()
        if location
    }
    with zipfile.ZipFile(artifact) as archive:
        notices = archive.read("notices/bundled-js.md").decode()
        bundled = set(re.findall(r"^## (\S+) - (\S+) \(", notices, re.MULTILINE))
        if not bundled:
            raise ValueError("No package identities in Vite's bundle report")
        for name, notice in (("tailwindcss", "tailwindcss.txt"), ("vite", "vite.md")):
            archive.getinfo(f"notices/{notice}")
            bundled.add((name, lock["packages"][f"node_modules/{name}"]["version"]))
    if missing := bundled - locked:
        raise ValueError(f"Bundle components missing from lockfile: {sorted(missing)}")
    return [
        {
            "type": "library",
            "name": name,
            "version": version,
            "purl": f"pkg:npm/{name.replace('@', '%40')}@{version}",
        }
        for name, version in sorted(bundled)
    ]


def image_inventory(artifact: Path, syft: str) -> dict[str, Any]:
    """Scan the final filesystem of a single-platform OCI archive."""
    with tarfile.open(artifact) as archive:
        (descriptor,) = json.loads(read_member(archive, "index.json"))["manifests"]
        algorithm, digest = descriptor["digest"].split(":")
        if algorithm != "sha256" or not re.fullmatch(r"[a-f0-9]{64}", digest):
            raise ValueError("Expected a SHA-256 OCI manifest digest")
        manifest = read_member(archive, f"blobs/sha256/{digest}")
        if hashlib.sha256(manifest).hexdigest() != digest or "layers" not in json.loads(
            manifest
        ):
            raise ValueError("Expected a verified single-platform OCI image manifest")
    result = subprocess.run(  # noqa: S603 -- Operator-selected scanner with fixed arguments.
        [
            syft,
            "scan",
            f"oci-archive:{artifact}",
            "--scope",
            "squashed",
            "-o",
            "cyclonedx-json",
        ],
        check=True,
        stdout=subprocess.PIPE,
        text=True,
    )
    bom = json.loads(result.stdout)
    if not bom.get("components"):
        raise ValueError("Syft returned an empty image inventory")
    bom["metadata"]["component"].setdefault("properties", []).append(
        {"name": "tachyron:oci-manifest-digest", "value": descriptor["digest"]}
    )
    return bom


def main() -> None:
    """Bind the inventory to the exact staged bytes and write a JSON sidecar."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("kind", choices=("package", "dashboard", "image"))
    parser.add_argument("artifact", type=Path)
    parser.add_argument("--version", help="Release version for a dashboard archive")
    parser.add_argument(
        "--lockfile", type=Path, default=Path("apps/web/package-lock.json")
    )
    parser.add_argument("--syft", default="syft")
    args = parser.parse_args()
    artifact = args.artifact.resolve()
    bom: dict[str, Any]
    component: dict[str, Any]
    components: list[dict[str, str]]
    if args.kind == "image":
        bom = image_inventory(artifact, args.syft)
    else:
        if args.kind == "package":
            component = package_inventory(artifact)
            components = []
        else:
            if not args.version:
                parser.error("--version is required for dashboard archives")
            component = {
                "type": "application",
                "name": "tachyron-web",
                "version": args.version,
            }
            components = dashboard_inventory(artifact, args.lockfile)
        bom = {
            "bomFormat": "CycloneDX",
            "specVersion": "1.6",
            "version": 1,
            "metadata": {
                "component": component,
                "tools": {
                    "components": [
                        {
                            "type": "application",
                            "name": "tachyron-release-sbom",
                            "version": "1",
                        }
                    ]
                },
            },
            "components": components,
        }
    with artifact.open("rb") as staged:
        digest = hashlib.file_digest(staged, "sha256").hexdigest()
    component = bom["metadata"]["component"]
    component.setdefault("hashes", []).append({"alg": "SHA-256", "content": digest})
    component.setdefault("properties", []).append(
        {"name": "tachyron:artifact-filename", "value": artifact.name}
    )
    artifact.with_name(f"{artifact.name}.cdx.json").write_text(
        json.dumps(bom, indent=2) + "\n", encoding="utf-8"
    )


if __name__ == "__main__":
    main()
