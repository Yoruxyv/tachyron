"""Stage only approved, sanitized campaign evidence files for upload."""
from hashlib import sha256
import json
import os
from pathlib import Path
import shutil
import stat


EVIDENCE = Path(os.environ["EVIDENCE"])
SEALED = EVIDENCE.parent / "sealed"
PRIVATE = EVIDENCE.parent / "private"
ALLOWED = {
    "runner.json", "lane.json", "initial.json", "resumed.json",
    "initial-broker.json", "resumed-broker.json",
    "initial-task-0.png", "initial-task-1.png", "resumed-task-0.png", "resumed-task-1.png",
    "fourth-task-0.png", "fourth-task-1.png",
}
MAX_BYTES = 25 * 2**20
HARNESS = Path(__file__).resolve().parent

def regular(path):
    return stat.S_ISREG(path.lstat().st_mode)

def known_secrets():
    inputs = []
    if PRIVATE.exists():
        for path in PRIVATE.rglob("*"):
            if path.is_symlink() or not path.is_file():
                continue
            if path.name not in {"operator.token", "password"} and not path.name.endswith(".password"):
                continue
            if path.stat().st_size <= 1024:
                value = path.read_bytes().strip()
                if len(value) >= 24:
                    inputs.append(value)
    return tuple(inputs)

def main():
    SEALED.mkdir(mode=0o700)
    secrets = known_secrets()
    files = {}
    for source in sorted(EVIDENCE.iterdir()):
        if source.name not in ALLOWED or not regular(source):
            raise SystemExit("Unexpected evidence file. Upload withheld.")
        if source.stat().st_size > MAX_BYTES:
            raise SystemExit("Evidence file exceeds the archive limit. Upload withheld.")
        content = source.read_bytes()
        if any(value in content for value in secrets) or b"PRIVATE KEY-----" in content or b"#distributed?grant=" in content:
            raise SystemExit("Evidence secret check failed. Upload withheld.")
        if source.suffix == ".json":
            json.loads(content)
        elif not content.startswith(b"\x89PNG\r\n\x1a\n"):
            raise SystemExit("Unrecognized image evidence. Upload withheld.")
        files[source.name] = content
    if sum(map(len, files.values())) > MAX_BYTES:
        raise SystemExit("Evidence archive exceeds the size limit. Upload withheld.")
    for name, value in files.items():
        (SEALED / name).write_bytes(value)
    for path in sorted(HARNESS.iterdir()):
        if regular(path) and path.suffix in {".py", ".cjs"}:
            shutil.copyfile(path, SEALED / path.name)
    workflow = HARNESS.parents[1] / "workflows/stock-linux-validation.yml"
    shutil.copyfile(workflow, SEALED / "stock-linux-validation.yml")
    (SEALED / "revisions.json").write_text(json.dumps({
        "product_sha": os.environ["PRODUCT_SHA"], "harness_sha": os.environ["GITHUB_SHA"],
        "lane": os.environ["LANE"], "run_id": os.environ["GITHUB_RUN_ID"]
    }, indent=2) + "\n", encoding="utf-8")
    sums = [f"{sha256(path.read_bytes()).hexdigest()}  {path.name}"
            for path in sorted(SEALED.iterdir())]
    (SEALED / "SHA256SUMS.txt").write_text("\n".join(sums) + "\n", encoding="ascii")

if __name__ == "__main__":
    main()
