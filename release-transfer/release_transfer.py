# Copyright (c) 2026 Hans Valerie
"""Move immutable, hash-bound bytes to a preapproved private GitHub release."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import sys
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from http.client import HTTPMessage, HTTPResponse
from pathlib import Path
from typing import BinaryIO, NoReturn, NotRequired, Self, TypedDict, cast

API = "https://api.github.com"
UPLOAD = "https://uploads.github.com"
REPOSITORY = "Yoruxyv/tachyron-release-staging"
SHA256 = re.compile(r"[a-f0-9]{64}")
SAFE = re.compile(r"[A-Za-z0-9](?:[A-Za-z0-9_.-]{0,126}[A-Za-z0-9])?")
DEVICE_NAMES = {
    "con",
    "prn",
    "aux",
    "nul",
    *(f"com{i}" for i in range(1, 10)),
    *(f"lpt{i}" for i in range(1, 10)),
}
MAX_ASSETS = 32
MAX_PACKET = 1024**3
MAX_JSON = 512 * 1024
ASSET_HOSTS = {"release-assets.githubusercontent.com", "objects.githubusercontent.com"}
API_VERSION = "2026-03-10"
STREAM_CHUNK = 1024 * 1024


class TransferError(Exception):
    """Sanitized transfer failure."""


class AssetRecord(TypedDict):
    id: int
    name: str
    state: str
    size: int
    digest: NotRequired[str | None]


class RepositoryRecord(TypedDict):
    id: int
    full_name: str
    private: bool
    visibility: str
    archived: bool


class InstallationRecord(TypedDict):
    total_count: int
    repositories: list[RepositoryRecord]


class ReleaseRecord(TypedDict):
    id: int
    draft: bool
    tag_name: str


class TargetRecord(TypedDict):
    approved: bool
    repository: str
    repository_id: int
    release_id: int
    tag: str
    draft: bool


class PacketFile(TypedDict):
    name: str
    size_bytes: int
    sha256: str


class PacketRecord(TypedDict):
    schema: int
    id: str
    kind: str
    files: list[PacketFile]
    candidate_manifest_sha256: NotRequired[str]


def require(condition: object, code: str) -> None:
    if not condition:
        raise TransferError(code)


def safe_asset(name: str) -> bool:
    return (
        SAFE.fullmatch(name) is not None
        and name.partition(".")[0].casefold() not in DEVICE_NAMES
    )


def parse_json(data: bytes) -> object:
    require(len(data) <= MAX_JSON, "metadata too large")
    try:
        return json.loads(data)
    except (ValueError, UnicodeError) as exc:
        raise TransferError("invalid JSON metadata") from exc


def hex_digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def load_small(path: Path) -> bytes:
    with path.open("rb") as handle:
        return handle.read(MAX_JSON + 1)


def file_digest(path: Path) -> str:
    with path.open("rb") as handle:
        return hashlib.file_digest(handle, "sha256").hexdigest()


@dataclass(frozen=True)
class Entry:
    name: str
    size: int
    sha256: str


@dataclass(frozen=True)
class Target:
    repository_id: int
    release_id: int
    tag: str
    draft: bool

    @classmethod
    def from_file(cls, path: Path) -> Self:
        return cls.from_bytes(load_small(path))

    @classmethod
    def from_bytes(cls, raw: bytes) -> Self:
        record = cast(TargetRecord, parse_json(raw))
        require(
            record["approved"] is True and record["repository"] == REPOSITORY,
            "destination has not been approved",
        )
        require(
            all(
                type(record[k]) is int and record[k] > 0
                for k in ("repository_id", "release_id")
            ),
            "destination IDs are invalid",
        )
        require(
            SAFE.fullmatch(record["tag"]) is not None and type(record["draft"]) is bool,
            "destination tag or release state is invalid",
        )
        return cls(
            record["repository_id"],
            record["release_id"],
            record["tag"],
            record["draft"],
        )


@dataclass(frozen=True)
class Packet:
    name: str
    raw: bytes
    files: tuple[Entry, ...]

    @property
    def manifest(self) -> Entry:
        return Entry(self.name, len(self.raw), hex_digest(self.raw))

    @classmethod
    def parse(cls, raw: bytes, expected: str, name: str) -> Self:
        require(
            SHA256.fullmatch(expected) is not None and hex_digest(raw) == expected,
            "trusted packet SHA-256 differs",
        )
        obj = cast(PacketRecord, parse_json(raw))
        require(
            obj["schema"] == 1 and SAFE.fullmatch(obj["id"]) is not None,
            "unsupported packet identity",
        )
        require(
            name == "seal-" + obj["id"] + ".json" and SAFE.fullmatch(name) is not None,
            "packet filename differs",
        )
        require(
            obj["kind"]
            in {"synthetic", "candidate", "corresponding-source", "o7-evidence"},
            "unrecognized packet kind",
        )
        if obj["kind"] != "synthetic":
            require(
                SHA256.fullmatch(obj.get("candidate_manifest_sha256", "")) is not None,
                "missing candidate-manifest identity",
            )
        rows = obj["files"]
        require(
            isinstance(rows, list) and 0 < len(rows) <= MAX_ASSETS,
            "unexpected packet size",
        )
        seen = {name.casefold()}
        entries: list[Entry] = []
        for row in rows:
            asset, size, code = row["name"], row["size_bytes"], row["sha256"]
            require(
                safe_asset(asset) and asset.casefold() not in seen,
                "unsafe or duplicate asset name",
            )
            require(
                type(size) is int and 0 < size <= MAX_PACKET and SHA256.fullmatch(code),
                "invalid asset size or digest",
            )
            seen.add(asset.casefold())
            entries.append(Entry(asset, size, code))
        require(
            sum(entry.size for entry in entries) + len(raw) <= MAX_PACKET,
            "packet storage cap exceeded",
        )
        return cls(name, raw, tuple(entries))


class NoRedirect(urllib.request.BaseHandler):
    handler_order = 100

    def http_error_302(
        self,
        req: urllib.request.Request,
        fp: BinaryIO,
        code: int,
        msg: str,
        headers: HTTPMessage,
    ) -> NoReturn:
        raise urllib.error.HTTPError(req.full_url, code, msg, headers, fp)

    http_error_301 = http_error_302
    http_error_303 = http_error_302
    http_error_307 = http_error_302
    http_error_308 = http_error_302


class GitHub:
    def __init__(
        self, token: str, opener: urllib.request.OpenerDirector | None = None
    ) -> None:
        require(
            re.fullmatch(r"ghs_[A-Za-z0-9_]+", token) is not None,
            "need a GitHub App installation token",
        )
        self.token = token
        self.opener = opener or urllib.request.build_opener(
            urllib.request.ProxyHandler({}), NoRedirect()
        )
        self.repo_base = f"/repos/{REPOSITORY}"

    def open_https(
        self,
        url: str,
        *,
        headers: dict[str, str],
        stream: BinaryIO | None = None,
        method: str | None = None,
        timeout: int = 90,
    ) -> HTTPResponse:
        if not url.startswith("https://"):
            raise TransferError("non-HTTPS request refused")
        host = urllib.parse.urlsplit(url).netloc
        if host not in {"api.github.com", "uploads.github.com"}:
            require(
                host in ASSET_HOSTS and not headers, "unapproved request destination"
            )
        return self.opener.open(
            urllib.request.Request(
                f"https://{url.removeprefix('https://')}",
                data=stream,
                headers=headers,
                method=method,
            ),
            timeout=timeout,
        )

    def request(
        self,
        base: str,
        path: str,
        *,
        accept: str = "application/vnd.github+json",
        stream: BinaryIO | None = None,
        length: int = 0,
        asset_redirect: bool = False,
    ) -> HTTPResponse:
        headers = {
            "Authorization": "Bearer " + self.token,
            "Accept": accept,
            "X-GitHub-Api-Version": API_VERSION,
        }
        if stream is not None:
            headers.update(
                {
                    "Content-Type": "application/octet-stream",
                    "Content-Length": str(length),
                }
            )
        try:
            return self.open_https(base + path, headers=headers, stream=stream)
        except urllib.error.HTTPError as exc:
            with exc:
                if not asset_redirect or exc.code != 302:
                    raise TransferError(
                        f"GitHub request refused (HTTP {exc.code})"
                    ) from None
                unsigned = exc.headers.get("Location", "")
            parts = urllib.parse.urlsplit(unsigned)
            require(
                parts.scheme == "https"
                and parts.netloc in ASSET_HOSTS
                and not parts.fragment,
                "unapproved download redirect",
            )
            try:
                return self.open_https(unsigned, headers={})
            except urllib.error.HTTPError as remote:
                with remote:
                    raise TransferError(
                        f"asset download refused (HTTP {remote.code})"
                    ) from None

    def get(self, path: str) -> object:
        with self.request(API, path) as response:
            return parse_json(response.read(MAX_JSON + 1))

    def destination(self, target: Target) -> None:
        allowed = cast(
            InstallationRecord, self.get("/installation/repositories?per_page=2")
        )
        require(
            allowed["total_count"] == 1
            and len(allowed["repositories"]) == 1
            and allowed["repositories"][0]["id"] == target.repository_id,
            "installation token is not limited to the approved repository",
        )
        repo = cast(RepositoryRecord, self.get(self.repo_base))
        require(
            repo["id"] == target.repository_id
            and repo["full_name"].casefold() == REPOSITORY.casefold()
            and repo["private"] is True
            and repo["visibility"] == "private"
            and repo["archived"] is False,
            "approved private repository could not be confirmed",
        )
        release = cast(
            ReleaseRecord, self.get(f"{self.repo_base}/releases/{target.release_id}")
        )
        require(
            release["id"] == target.release_id
            and release["draft"] is target.draft
            and release["tag_name"] == target.tag,
            "approved release identity or state differs",
        )

    def assets(self, target: Target) -> dict[str, AssetRecord]:
        rows = cast(
            list[AssetRecord],
            self.get(
                f"{self.repo_base}/releases/{target.release_id}/assets?per_page=100"
            ),
        )
        require(
            isinstance(rows, list) and len(rows) < 100,
            "too many assets in staging release",
        )
        result: dict[str, AssetRecord] = {}
        for row in rows:
            key = row["name"].casefold()
            require(
                key not in result and type(row["id"]) is int and row["id"] > 0,
                "ambiguous release asset identity",
            )
            result[key] = row
        return result

    def upload(self, target: Target, entry: Entry, file: Path) -> AssetRecord:
        require(target.draft, "write access is limited to private drafts")
        self.destination(target)
        query = urllib.parse.urlencode({"name": entry.name})
        url = f"{self.repo_base}/releases/{target.release_id}/assets?{query}"
        with (
            file.open("rb") as stream,
            self.request(UPLOAD, url, stream=stream, length=entry.size) as response,
        ):
            return cast(AssetRecord, parse_json(response.read(MAX_JSON + 1)))

    def body(self, asset_id: int) -> HTTPResponse:
        return self.request(
            API,
            f"{self.repo_base}/releases/assets/{asset_id}",
            accept="application/octet-stream",
            asset_redirect=True,
        )


def local_file(root: Path, entry: Entry) -> Path:
    current = root / entry.name
    require(
        not current.is_symlink()
        and current.is_file()
        and current.resolve() == current
        and current.stat().st_size == entry.size
        and file_digest(current) == entry.sha256,
        "local asset is missing, aliased or differs from the packet",
    )
    return current


def checked_asset(entry: Entry, remote: AssetRecord) -> int:
    require(
        remote["state"] == "uploaded"
        and remote["name"] == entry.name
        and remote["size"] == entry.size
        and type(remote["id"]) is int
        and remote["id"] > 0,
        "remote asset identity or size differs",
    )
    metadata = remote.get("digest")
    require(
        metadata in {None, "", "sha256:" + entry.sha256},
        "remote asset metadata digest differs",
    )
    return remote["id"]


def verify_body(
    client: GitHub,
    remote_id: int,
    entry: Entry,
    output: BinaryIO | None = None,
) -> None:
    digest = hashlib.sha256()
    remaining = entry.size
    with client.body(remote_id) as stream:
        while chunk := stream.read(STREAM_CHUNK):
            remaining -= len(chunk)
            require(remaining >= 0, "remote asset larger than the sealed input")
            digest.update(chunk)
            if output is not None:
                output.write(chunk)
    require(
        remaining == 0 and digest.hexdigest() == entry.sha256,
        "remote asset byte digest differs",
    )


def transfer(client: GitHub, target: Target, root: Path, packet: Packet) -> None:
    require(target.draft, "uploads require a preapproved private draft")
    root = root.resolve(strict=True)
    entries = (*packet.files, packet.manifest)
    for entry in entries:
        local_file(root, entry)
    client.destination(target)
    assets = client.assets(target)
    if packet.name.casefold() in assets:
        require(
            all(entry.name.casefold() in assets for entry in entries),
            "existing packet marker has missing payload assets",
        )
    # Check conflicts before adding a file. The marker is always written last.
    for entry in entries:
        existing = assets.get(entry.name.casefold())
        if existing is not None:
            verify_body(client, checked_asset(entry, existing), entry)
    for entry in entries:
        if entry.name.casefold() in assets:
            continue
        remote = client.upload(target, entry, local_file(root, entry))
        verify_body(client, checked_asset(entry, remote), entry)
    client.destination(target)


def download(
    client: GitHub, target: Target, directory: Path, name: str, expected: str
) -> int:
    require(
        SAFE.fullmatch(name) is not None and SHA256.fullmatch(expected) is not None,
        "unsafe packet identity",
    )
    client.destination(target)
    assets = client.assets(target)
    meta = assets.get(name.casefold())
    if (
        meta is None
        or type(meta["size"]) is not int
        or not 0 < meta["size"] <= MAX_JSON
    ):
        raise TransferError("packet completion asset missing or invalid")
    ref = Entry(name, meta["size"], expected)
    with client.body(checked_asset(ref, meta)) as source:
        packet = Packet.parse(source.read(MAX_JSON + 1), expected, name)
    require(packet.manifest.size == ref.size, "packet completion asset size differs")
    directory.mkdir(exist_ok=False)
    for entry in packet.files:
        remote = assets.get(entry.name.casefold())
        if remote is None:
            raise TransferError("packet payload missing")
        temporary = directory / (".partial-" + entry.name)
        try:
            with temporary.open("xb") as output:
                verify_body(client, checked_asset(entry, remote), entry, output)
            temporary.rename(directory / entry.name)
        finally:
            temporary.unlink(missing_ok=True)
    client.destination(target)
    (directory / packet.name).write_bytes(packet.raw)
    return len(packet.files)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("operation", choices=("upload", "download"))
    parser.add_argument("--target", type=Path, required=True)
    parser.add_argument("--root", type=Path, required=True)
    parser.add_argument("--manifest", required=True)
    parser.add_argument("--expected", required=True)
    args = parser.parse_args()
    try:
        require(SAFE.fullmatch(args.manifest) is not None, "invalid packet filename")
        target = (
            Target.from_bytes(sys.stdin.buffer.read(MAX_JSON + 1))
            if args.target == Path("-")
            else Target.from_file(args.target)
        )
        client = GitHub(os.environ.get("PRIVATE_RELEASE_TOKEN", ""))
        if args.operation == "upload":
            require(
                os.environ.get("GITHUB_ACTIONS") == "true"
                and os.environ.get("RUNNER_ENVIRONMENT") == "github-hosted"
                and os.environ.get("GITHUB_EVENT_NAME") == "workflow_dispatch"
                and os.environ.get("GITHUB_REPOSITORY") == "Yoruxyv/tachyron"
                and os.environ.get("GITHUB_REF") == "refs/heads/main"
                and os.environ.get("GITHUB_RUN_ATTEMPT") == "1",
                "upload context is not approved",
            )
            packet = Packet.parse(
                load_small(args.root / args.manifest), args.expected, args.manifest
            )
            transfer(client, target, args.root, packet)
            count = len(packet.files)
        else:
            count = download(client, target, args.root, args.manifest, args.expected)
        sys.stdout.write(f"Verified {count} sealed payload files\n")
    except TransferError as exc:
        sys.stderr.write(f"Private release transfer stopped: {exc}\n")
        return 1
    except (OSError, AttributeError, KeyError, TypeError, ValueError):
        sys.stderr.write("Private release transfer stopped: I/O or metadata error\n")
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
