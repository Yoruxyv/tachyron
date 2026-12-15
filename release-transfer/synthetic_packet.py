# Copyright (c) 2026 Hans Valerie
"""Create a deterministic tiny transfer packet without any product files."""

import hashlib
import json
import sys
from pathlib import Path

IDENTITY = "synthetic-transfer-v1"


def prepare(root: Path) -> str:
    root.mkdir(exist_ok=False)
    contents = {
        "fixture-note.txt": b"Tachyron private release transfer check.\n",
        "fixture-bytes.bin": bytes(range(256)) * 16,
    }
    rows: list[dict[str, int | str]] = []
    for name, data in contents.items():
        (root / name).write_bytes(data)
        rows.append(
            {
                "name": name,
                "size_bytes": len(data),
                "sha256": hashlib.sha256(data).hexdigest(),
            }
        )
    raw = (
        json.dumps(
            {"schema": 1, "id": IDENTITY, "kind": "synthetic", "files": rows},
            sort_keys=True,
            separators=(",", ":"),
        )
        + "\n"
    ).encode("utf-8")
    (root / f"seal-{IDENTITY}.json").write_bytes(raw)
    return hashlib.sha256(raw).hexdigest()


if __name__ == "__main__":
    sys.stdout.write(prepare(Path(sys.argv[1])) + "\n")
