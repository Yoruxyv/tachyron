# Copyright (c) 2026 Hans Valerie
"""Run one manual synthetic draft transfer and verify credential boundaries."""

import argparse
import os
import sys
import urllib.error
from collections.abc import Callable, Mapping
from datetime import UTC, datetime
from pathlib import Path
from typing import TypedDict, cast

from release_transfer import (
    API,
    GitHub,
    Packet,
    PacketRecord,
    Target,
    TransferError,
    load_small,
    parse_json,
    require,
    transfer,
)

WORKFLOW = "Yoruxyv/tachyron/.github/workflows/private-release-transfer-synthetic.yml@refs/heads/main"
NAME = "seal-synthetic-transfer-v1.json"


class IssuanceRecord(TypedDict):
    expires_at: str
    repository_ids: list[int]
    permissions: dict[str, str]


def check_context(env: Mapping[str, str]) -> None:
    reviewed = env.get("REVIEWED_WORKFLOW_COMMIT", "")
    require(
        len(reviewed) == 40
        and all(letter in "0123456789abcdef" for letter in reviewed)
        and env.get("GITHUB_SHA") == reviewed
        and env.get("GITHUB_EVENT_NAME") == "workflow_dispatch"
        and env.get("RUNNER_ENVIRONMENT") == "github-hosted"
        and env.get("GITHUB_RUN_ATTEMPT") == "1"
        and env.get("GITHUB_WORKFLOW_REF") == WORKFLOW,
        "unapproved workflow execution",
    )


def check_issuance(raw: bytes, target: Target, now: datetime) -> None:
    record = cast(IssuanceRecord, parse_json(raw))
    expires = datetime.fromisoformat(record["expires_at"].replace("Z", "+00:00"))
    require(
        expires.tzinfo is not None and 90 < (expires - now).total_seconds() <= 3600,
        "installation token expiry is outside the approved window",
    )
    require(
        record["repository_ids"] == [target.repository_id]
        and record["permissions"] == {"contents": "write", "metadata": "read"},
        "installation token issuance scope differs",
    )


def expect_status(
    client: GitHub,
    path: str,
    code: int,
    *,
    authorization: bool = False,
    method: str = "GET",
) -> None:
    headers = {
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2026-03-10",
    }
    if authorization:
        headers["Authorization"] = "Bearer " + client.token
    try:
        with client.open_https(
            API + path, headers=headers, method=method, timeout=30
        ) as response:
            status = response.status
    except urllib.error.HTTPError as response:
        with response:
            status = response.code
    require(status == code, f"credential boundary test expected HTTP {code}")


def run_proof(client: GitHub, target: Target, root: Path, expected: str) -> None:
    require(
        target.draft and target.tag == "synthetic-transfer-test",
        "expected synthetic-only draft",
    )
    raw = load_small(root / NAME)
    require(
        cast(PacketRecord, parse_json(raw))["kind"] == "synthetic",
        "fixture contains non-synthetic input",
    )
    packet = Packet.parse(raw, expected, NAME)
    require(
        {path.name for path in root.iterdir()}
        == {"fixture-note.txt", "fixture-bytes.bin", NAME},
        "unexpected files in synthetic fixture",
    )
    client.destination(target)
    require(not client.assets(target), "synthetic draft is already in use")
    expect_status(client, client.repo_base, 404)
    expect_status(client, f"{client.repo_base}/releases/{target.release_id}", 404)
    transfer(client, target, root, packet)
    rows = client.assets(target)
    require(
        set(rows)
        == {entry.name.casefold() for entry in (*packet.files, packet.manifest)},
        "signed-off draft contains assets outside the synthetic test",
    )
    for row in rows.values():
        expect_status(client, f"{client.repo_base}/releases/assets/{row['id']}", 404)


def revoke(client: GitHub) -> None:
    expect_status(
        client, "/installation/token", 204, authorization=True, method="DELETE"
    )
    expect_status(client, "/installation/repositories", 401, authorization=True)


def run_once(client: GitHub, operation: Callable[[], None]) -> None:
    try:
        operation()
    finally:
        revoke(client)


def run_reviewed(
    client: GitHub, env: Mapping[str, str], fixture: Path, expected: str
) -> None:
    check_context(env)
    target = Target.from_bytes(env["PRIVATE_RELEASE_TARGET"].encode())
    check_issuance(env["PRIVATE_RELEASE_ISSUANCE"].encode(), target, datetime.now(UTC))
    run_proof(client, target, fixture, expected)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("fixture", type=Path)
    parser.add_argument("sha256")
    args = parser.parse_args()
    try:
        client = GitHub(os.environ.get("PRIVATE_RELEASE_TOKEN", ""))
        run_once(
            client, lambda: run_reviewed(client, os.environ, args.fixture, args.sha256)
        )
    except (TransferError, OSError, AttributeError, KeyError, TypeError, ValueError):
        sys.stderr.write(
            "Synthetic transfer withheld. Check approved configuration and private readback.\n"
        )
        return 1
    sys.stdout.write(
        "Synthetic transfer verified: exact bytes, private access refusal, scoped token, revocation refusal.\n"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
