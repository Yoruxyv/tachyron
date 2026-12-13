# Copyright (c) 2026 Hans Valerie
"""Read shipped Python metadata, browser notices and source files in place."""

import hashlib
import json
import re
import stat
import tarfile
import zipfile
from collections.abc import Iterator
from email import policy
from email.parser import BytesParser
from pathlib import Path, PurePosixPath
from typing import IO, Any, NoReturn, TypeVar, cast

Member = TypeVar("Member")

METADATA_LIMIT = 16 * 1024 * 1024


def sha256_hash(digest: str) -> list[dict[str, str]]:
    return [{"alg": "SHA-256", "content": digest}]


def object_fields(value: object, label: str) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise TypeError(f"Expected a JSON object for {label}")
    return cast("dict[str, Any]", value)


def unique_fields(items: list[tuple[str, Any]]) -> dict[str, Any]:
    value = dict(items)
    if len(value) != len(items):
        raise ValueError("Duplicate JSON object fields")
    return value


def invalid_constant(token: str) -> NoReturn:
    raise ValueError(f"Invalid JSON number: {token}")


def json_object(raw: str | bytes, label: str) -> dict[str, Any]:
    result = json.loads(
        raw, object_pairs_hook=unique_fields, parse_constant=invalid_constant
    )
    return object_fields(result, label)


def tar_stream(archive: tarfile.TarFile, member: tarfile.TarInfo) -> IO[bytes]:
    if not member.isfile() or (stream := archive.extractfile(member)) is None:
        raise ValueError("Expected a regular TAR member")
    return stream


def zip_stream(archive: zipfile.ZipFile, member: zipfile.ZipInfo) -> IO[bytes]:
    mode = stat.S_IFMT(member.external_attr >> 16)
    if member.is_dir() or mode not in (0, stat.S_IFREG) or member.flag_bits & 1:
        raise ValueError("Expected an unencrypted regular ZIP member")
    return archive.open(member)


def hash_stream(stream: IO[bytes]) -> str:
    digest = hashlib.sha256()
    for chunk in iter(lambda: stream.read(1024 * 1024), b""):
        digest.update(chunk)
    return digest.hexdigest()


def read_metadata(stream: IO[bytes]) -> bytes:
    with stream:
        data = stream.read(METADATA_LIMIT + 1)
    if len(data) > METADATA_LIMIT:
        raise ValueError("Archive metadata exceeds the supported size")
    return data


def one_member(members: list[Member], label: str) -> Member:
    if len(members) != 1:
        raise ValueError(f"Expected exactly one {label}")
    return members[0]


def wheel_metadata(artifact: Path) -> bytes:
    with zipfile.ZipFile(artifact) as archive:
        member = one_member(
            [
                member
                for member in archive.infolist()
                if member.filename.endswith(".dist-info/METADATA")
                and member.filename.count("/") == 1
            ],
            "wheel METADATA member",
        )
        return read_metadata(zip_stream(archive, member))


def sdist_metadata(artifact: Path) -> bytes:
    with tarfile.open(artifact) as archive:
        member = one_member(
            [
                member
                for member in archive
                if member.name.endswith("/PKG-INFO") and member.name.count("/") == 1
            ],
            "sdist PKG-INFO member",
        )
        return read_metadata(tar_stream(archive, member))


def package_inventory(artifact: Path) -> dict[str, Any]:
    """Read declared distribution metadata without claiming installed dependencies."""
    raw = (
        wheel_metadata(artifact)
        if artifact.suffix == ".whl"
        else sdist_metadata(artifact)
    )
    metadata = BytesParser(policy=policy.default).parsebytes(raw)
    name = one_member(metadata.get_all("Name", []), "package Name header")
    version = one_member(metadata.get_all("Version", []), "package Version header")
    if metadata.defects or not name.strip() or not version.strip():
        raise ValueError("Malformed Python distribution metadata")
    return {
        "type": "library",
        "name": str(name),
        "version": str(version),
        "properties": [
            {"name": "tachyron:declared-requirement", "value": str(value)}
            for value in metadata.get_all("Requires-Dist", [])
        ],
    }


def zip_notice(archive: zipfile.ZipFile, name: str) -> bytes:
    member = one_member(
        [item for item in archive.infolist() if item.filename == f"notices/{name}"],
        f"dashboard notice {name}",
    )
    data = read_metadata(zip_stream(archive, member))
    if not data.strip():
        raise ValueError(f"Empty dashboard notice: {name}")
    return data


def package_version(entry: object, label: str) -> str | None:
    value = object_fields(entry, label).get("version")
    return value if isinstance(value, str) and value else None


def dashboard_inventory(artifact: Path, lockfile: Path) -> list[dict[str, Any]]:
    """Reconcile shipped bundle identities and embedded tooling with locked inputs."""
    lock = json_object(lockfile.read_bytes(), "npm lockfile")
    packages = object_fields(lock.get("packages"), "npm lockfile packages")
    locked = {
        (location.rsplit("node_modules/", 1)[-1], version)
        for location, entry in packages.items()
        if location.startswith("node_modules/")
        and (version := package_version(entry, location)) is not None
    }
    with zipfile.ZipFile(artifact) as archive:
        report = zip_notice(archive, "bundled-js.md").decode("utf-8")
        headings = re.findall(r"^## .+$", report, re.MULTILINE)
        bundled = set(re.findall(r"^## (\S+) - (\S+) \(", report, re.MULTILINE))
        if not bundled or len(headings) != len(bundled):
            raise ValueError("Invalid package identities in Vite's bundle report")
        for name, notice in (("tailwindcss", "tailwindcss.txt"), ("vite", "vite.md")):
            zip_notice(archive, notice)
            version = package_version(packages.get(f"node_modules/{name}", {}), name)
            if version is None:
                raise ValueError(f"Missing locked dashboard tooling: {name}")
            bundled.add((name, version))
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


def source_file(name: str, stream: IO[bytes]) -> dict[str, Any]:
    with stream:
        path = PurePosixPath(name)
        if (
            not path.parts
            or path.is_absolute()
            or ".." in path.parts
            or "\\" in name
            or ":" in name
        ):
            raise ValueError("Invalid source archive path")
        digest = hash_stream(stream)
    return {"type": "file", "name": path.as_posix(), "hashes": sha256_hash(digest)}


def zip_source_files(artifact: Path) -> Iterator[dict[str, Any]]:
    with zipfile.ZipFile(artifact) as archive:
        for item in archive.infolist():
            if not item.is_dir():
                yield source_file(item.filename, zip_stream(archive, item))


def tar_source_files(artifact: Path) -> Iterator[dict[str, Any]]:
    with tarfile.open(artifact) as archive:
        for item in archive:
            if not item.isdir():
                yield source_file(item.name, tar_stream(archive, item))


def archive_inventory(
    kind: str, artifact: Path, version: str | None
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    if kind == "package":
        return package_inventory(artifact), []
    items = (
        zip_source_files(artifact)
        if artifact.suffix == ".zip"
        else tar_source_files(artifact)
    )
    files = sorted(items, key=lambda item: item["name"])
    if not files or len({item["name"] for item in files}) != len(files):
        raise ValueError("Empty source archive or duplicate file paths")
    return {"type": "application", "name": "tachyron", "version": version}, files
