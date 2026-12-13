# Copyright (c) 2026 Hans Valerie
"""Regression coverage for the staged-artifact SBOM command."""

import hashlib
import io
import json
import subprocess
import tarfile
import zipfile
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from scripts import release_sbom as sbom
from scripts import release_sbom_image as image

METADATA = (
    b"Metadata-Version: 2.4\nName: tachyron\nVersion: 0.1.0\n"
    b"Requires-Dist: Pillow>=13\nRequires-Dist: uvicorn; extra == 'api'\n"
)
REPORT = "# Licenses\n\n## @example/scope - 1.2.3 (MIT)\n"
LOCK = {
    "packages": {
        "": {"name": "dashboard"},
        "node_modules/@example/scope": {"version": "1.2.3"},
        "node_modules/tailwindcss": {"version": "4.0.0"},
        "node_modules/vite": {"version": "8.0.0"},
        "node_modules/test-only": {"version": "9.9.9"},
    }
}


def _json_bytes(data: object) -> bytes:
    return json.dumps(data).encode()


def _tar(path: Path, files: list[tuple[str, bytes]]) -> Path:
    with tarfile.open(path, "w:gz" if path.suffix == ".gz" else "w") as archive:
        for name, data in files:
            member = tarfile.TarInfo(name)
            member.size = len(data)
            archive.addfile(member, io.BytesIO(data))
    return path


def _zip(path: Path, files: list[tuple[str, bytes]]) -> Path:
    with zipfile.ZipFile(path, "w") as archive:
        for name, data in files:
            archive.writestr(name, data)
    return path


def _dashboard(tmp_path: Path, report: str = REPORT) -> tuple[Path, Path]:
    artifact = _zip(
        tmp_path / "dashboard.zip",
        [
            ("notices/bundled-js.md", report.encode()),
            ("notices/tailwindcss.txt", b"Tailwind license"),
            ("notices/vite.md", b"Vite license"),
        ],
    )
    lockfile = tmp_path / "package-lock.json"
    lockfile.write_bytes(_json_bytes(LOCK))
    return artifact, lockfile


def _blob(contents: bytes, media_type: str) -> tuple[dict[str, Any], tuple[str, bytes]]:
    digest = hashlib.sha256(contents).hexdigest()
    ref: dict[str, Any] = {
        "mediaType": media_type,
        "digest": f"sha256:{digest}",
        "size": len(contents),
    }
    return ref, (f"blobs/sha256/{digest}", contents)


def _oci(tmp_path: Path, problem: str | None = None) -> tuple[Path, str]:
    diff_ids = [] if problem == "config-diff-ids" else ["sha256:" + "a" * 64]
    config, config_blob = _blob(
        _json_bytes(
            {
                "architecture": "amd64",
                "os": "linux",
                "rootfs": {"type": "layers", "diff_ids": diff_ids},
            }
        ),
        image.CONFIG_TYPE,
    )
    layer, layer_blob = _blob(
        b"compressed bytes", "application/vnd.oci.image.layer.v1.tar+gzip"
    )
    if problem == "layer-digest":
        layer_blob = layer_blob[0], b"invalid!!! bytes"
    if problem == "layer-descriptor":
        layer["mediaType"] = ["invalid"]
    manifest, manifest_blob = _blob(
        _json_bytes({"schemaVersion": 2, "config": config, "layers": [layer]}),
        image.MANIFEST_TYPE,
    )
    descriptors: list[Any] = [manifest]
    if problem == "size":
        manifest["size"] = True
    if problem == "digest":
        manifest["digest"] = "sha256:short"
    if problem == "manifest-bytes":
        manifest_blob = manifest_blob[0], manifest_blob[1][:-1] + b"X"
    if problem == "manifest-type":
        manifest["mediaType"] = "application/vnd.oci.image.index.v1+json"
    if problem == "multiple":
        descriptors.append(manifest)
    blobs: list[tuple[str, bytes]] = [config_blob, layer_blob, manifest_blob]
    if problem == "duplicate":
        blobs.append(manifest_blob)
    return (
        _tar(
            tmp_path / "image.tar",
            [
                (
                    "index.json",
                    _json_bytes({"schemaVersion": 2, "manifests": descriptors}),
                ),
                *blobs,
            ],
        ),
        manifest["digest"],
    )


def _document() -> dict[str, Any]:
    return {
        "bomFormat": "CycloneDX",
        "specVersion": "1.6",
        "version": 1,
        "metadata": {"component": {"type": "container", "name": "fixture"}},
        "components": [{"type": "library", "name": "fixture-lib", "version": "1.0"}],
    }


def _mock_syft(
    monkeypatch: pytest.MonkeyPatch,
    scan: str,
    *,
    before_scan: Callable[[], object] | None = None,
    version_output: str = '{"version":"1.57.2"}',
) -> list[list[str]]:
    commands: list[list[str]] = []

    def run(command: list[str], **_kwargs: Any) -> subprocess.CompletedProcess[str]:
        commands.append(command)
        if command[1] == "version":
            return subprocess.CompletedProcess(command, 0, version_output, "")
        if before_scan is not None:
            before_scan()
        return subprocess.CompletedProcess(command, 0, scan, "")

    monkeypatch.setattr(image.subprocess, "run", run)
    return commands


def _read(path: Path) -> dict[str, Any]:
    return json.loads(path.read_text(encoding="utf-8"))


def _properties(block: dict[str, Any]) -> dict[str, str]:
    return {item["name"]: item["value"] for item in block["properties"]}


@pytest.mark.parametrize("wheel", [True, False], ids=["wheel", "sdist"])
def test_python_archives_bind_actual_metadata(tmp_path: Path, wheel: bool) -> None:
    artifact = (
        _zip(tmp_path / "tachyron.whl", [("project.dist-info/METADATA", METADATA)])
        if wheel
        else _tar(tmp_path / "tachyron.tar.gz", [("project/PKG-INFO", METADATA)])
    )
    bom = _read(sbom.generate("package", artifact))
    component = bom["metadata"]["component"]
    assert (component["name"], component["version"], bom["components"]) == (
        "tachyron",
        "0.1.0",
        [],
    )
    assert [
        prop["value"]
        for prop in component["properties"]
        if prop["name"] == "tachyron:declared-requirement"
    ] == ["Pillow>=13", "uvicorn; extra == 'api'"]
    assert component["hashes"] == [
        {"alg": "SHA-256", "content": hashlib.sha256(artifact.read_bytes()).hexdigest()}
    ]
    assert _properties(component)["tachyron:artifact-filename"] == artifact.name
    assert _properties(bom["metadata"])["tachyron:python-version"]


def test_rejects_duplicate_or_incomplete_package_metadata(tmp_path: Path) -> None:
    artifact = _zip(
        tmp_path / "duplicate.whl",
        [("one.dist-info/METADATA", METADATA), ("two.dist-info/METADATA", METADATA)],
    )
    with pytest.raises(ValueError, match="exactly one wheel METADATA"):
        sbom.generate("package", artifact)
    malformed = _tar(
        tmp_path / "missing.tar", [("project/PKG-INFO", b"Name: project\n")]
    )
    with pytest.raises(ValueError, match="Version header"):
        sbom.generate("package", malformed)
    assert not list(tmp_path.glob("*.cdx.json"))


def test_dashboard_inventory_reconciles_embedded_tooling(tmp_path: Path) -> None:
    artifact, lockfile = _dashboard(tmp_path)
    bom = _read(sbom.generate("dashboard", artifact, lockfile=lockfile, version="2.1"))
    component = bom["metadata"]["component"]
    assert component["version"] == "2.1"
    assert (
        _properties(component)["tachyron:npm-lockfile-sha256"]
        == hashlib.sha256(lockfile.read_bytes()).hexdigest()
    )
    assert [(item["name"], item["version"]) for item in bom["components"]] == [
        ("@example/scope", "1.2.3"),
        ("tailwindcss", "4.0.0"),
        ("vite", "8.0.0"),
    ]
    assert bom["components"][0]["purl"] == "pkg:npm/%40example/scope@1.2.3"


@pytest.mark.parametrize(
    ("report", "failure"),
    [
        (REPORT.replace("1.2.3", "2.0.0"), "missing from lockfile"),
        (REPORT + "\n## broken record\n", "Invalid package identities"),
    ],
)
def test_dashboard_rejects_bad_notice_records(
    tmp_path: Path, report: str, failure: str
) -> None:
    artifact, lockfile = _dashboard(tmp_path, report)
    with pytest.raises(ValueError, match=failure):
        sbom.generate("dashboard", artifact, lockfile=lockfile, version="2.1")


@pytest.mark.parametrize("zipped", [False, True], ids=["tar", "zip"])
def test_generic_source_inventories_exact_regular_files(
    tmp_path: Path, zipped: bool
) -> None:
    files = [("project/docs/readme.md", b"readme"), ("project/source.py", b"code")]
    artifact = (
        _zip(tmp_path / "source.zip", files)
        if zipped
        else _tar(tmp_path / "source.tar", files)
    )
    sidecar = tmp_path / "review.json"
    bom = _read(sbom.generate("source", artifact, version="2.0", output=sidecar))
    assert bom["components"] == [
        {
            "type": "file",
            "name": name,
            "hashes": [{"alg": "SHA-256", "content": hashlib.sha256(data).hexdigest()}],
        }
        for name, data in files
    ]
    assert "separately" in _properties(bom["metadata"])["tachyron:inventory-coverage"]


def test_image_binds_archive_and_verified_oci_manifest(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    artifact, manifest = _oci(tmp_path)
    calls = _mock_syft(monkeypatch, json.dumps(_document()))
    result = _read(sbom.generate("image", artifact, syft="selected-syft"))
    component = result["metadata"]["component"]
    assert _properties(component)["tachyron:oci-manifest-digest"] == manifest
    assert _properties(result["metadata"])["tachyron:syft-version"] == "1.57.2"
    assert (
        component["hashes"][0]["content"]
        == hashlib.sha256(artifact.read_bytes()).hexdigest()
    )
    assert calls[0] == ["selected-syft", "version", "-o", "json"]
    assert calls[1][3:] == [
        "--source-name",
        artifact.name,
        "--scope",
        "squashed",
        "-o",
        "cyclonedx-json@1.6",
    ]
    assert calls[1][2] != f"oci-archive:{artifact}"
    assert not Path(calls[1][2].removeprefix("oci-archive:")).exists()


@pytest.mark.parametrize(
    ("problem", "failure"),
    [
        ("size", "descriptor size"),
        ("digest", "descriptor digest"),
        ("manifest-type", "media type"),
        ("manifest-bytes", "blob digest mismatch"),
        ("multiple", "exactly one OCI platform"),
        ("duplicate", "Duplicate OCI archive member"),
        ("layer-digest", "layer blob digest mismatch"),
        ("layer-descriptor", "media type"),
        ("config-diff-ids", "diff IDs"),
    ],
)
def test_bad_oci_fails_before_scanner(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, problem: str, failure: str
) -> None:
    artifact, _ = _oci(tmp_path, problem)
    calls = _mock_syft(monkeypatch, json.dumps(_document()))
    with pytest.raises(ValueError, match=failure):
        sbom.generate("image", artifact)
    assert not calls
    assert not list(tmp_path.glob("*.cdx.json"))


@pytest.mark.parametrize(
    ("scan", "message"),
    [
        ("[", "Malformed Syft scan"),
        ('{"components":[],"components":[]}', "Malformed Syft scan"),
        ("[]", "Malformed Syft scan"),
        ('{"metadata":[]}', "Syft inventory metadata"),
        (json.dumps({**_document(), "components": []}), "empty or malformed"),
        (json.dumps({**_document(), "specVersion": "1.7"}), "CycloneDX 1.6"),
        (
            json.dumps(
                {**_document(), "components": [{"type": "bogus", "name": "one"}]}
            ),
            "schema validation",
        ),
    ],
)
def test_malformed_scans_never_publish(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, scan: str, message: str
) -> None:
    artifact, _ = _oci(tmp_path)
    _mock_syft(monkeypatch, scan)
    with pytest.raises((TypeError, ValueError), match=message):
        sbom.generate("image", artifact)
    assert not list(tmp_path.glob("*.cdx.json"))


def test_mutated_input_preserves_previous_sidecar_and_cleans_temp_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    artifact, _ = _oci(tmp_path)
    old_sidecar = tmp_path / "sidecar.json"
    old_sidecar.write_text("prior sidecar", encoding="utf-8")
    _mock_syft(
        monkeypatch,
        json.dumps(_document()),
        before_scan=lambda: artifact.write_bytes(b"changed during scan"),
    )
    with pytest.raises(ValueError, match="Input changed during inventory generation"):
        sbom.generate("image", artifact, output=old_sidecar)
    assert old_sidecar.read_text(encoding="utf-8") == "prior sidecar"
    assert set(tmp_path.iterdir()) == {artifact, old_sidecar}


def test_mutated_lockfile_is_rejected(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    artifact, lockfile = _dashboard(tmp_path)
    reconcile = sbom.dashboard_inventory

    def changed(snapshot: Path, locked: Path) -> list[dict[str, Any]]:
        lockfile.write_text("{}", encoding="utf-8")
        return reconcile(snapshot, locked)

    monkeypatch.setattr(sbom, "dashboard_inventory", changed)
    with pytest.raises(
        ValueError, match="Input changed during inventory generation: package-lock"
    ):
        sbom.generate("dashboard", artifact, lockfile=lockfile, version="1")
    assert not list(tmp_path.glob("*.cdx.json"))


def test_malformed_archives_never_publish(tmp_path: Path) -> None:
    broken = tmp_path / "corrupt.whl"
    broken.write_bytes(b"not a zip")
    with pytest.raises(zipfile.BadZipFile):
        sbom.generate("package", broken)
    traversal = _tar(tmp_path / "bad-source.tar", [("../source.py", b"no")])
    with pytest.raises(ValueError, match="Invalid source archive path"):
        sbom.generate("source", traversal, version="1")
    assert not list(tmp_path.glob("*.cdx.json"))
