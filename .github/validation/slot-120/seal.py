"""Archive only exact sources and bounded synthetic evidence."""
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import shutil

root = Path(os.environ["EVIDENCE"])
kit = Path(os.environ["RAW_KIT"])
source = Path(__file__).parent
target = root.parent / "sealed"
pattern = re.compile(r"(?:runner|lane)\.json|input-(?:small|large)\.png|(?:slots[12]|fault)-[0-9]{2}\.png")
secrets = []
for arm in ("fault", "slots1", "slots2"):
    for name in ("consumer.password", "operator.password", "producer/password"):
        path = root.parent / arm / "private" / name
        if path.is_file():
            value = path.read_bytes().strip()
            if value:
                secrets.append(value)
files = sorted(root.iterdir())
if len(files) > 28 or any(path.is_symlink() or not path.is_file() or not pattern.fullmatch(path.name) for path in files):
    raise ValueError("Unexpected evidence entry")
if sum(path.stat().st_size for path in files) > 6 * 2**20:
    raise ValueError("Evidence archive bound exceeded")
target.mkdir(mode=0o700)
for path in files:
    content = path.read_bytes()
    if any(secret in content for secret in secrets) or b"PRIVATE KEY-----" in content:
        raise ValueError("Credential marker in evidence")
    (target / path.name).write_bytes(content)
for name in ("compare.py", "fault.py", "seal.py", "protocol.md"):
    shutil.copyfile(source / name, target / name)
for name in ("raw-lane.py", "runner.py", "container-probe.py"):
    shutil.copyfile(kit / name, target / name)
shutil.copyfile(source.parents[1] / "workflows" / "stream-slots-120.yml", target / "stream-slots-120.yml")
revision = {name.lower(): os.environ[name] for name in ("PRODUCT_SHA", "RAW_SHA", "GITHUB_SHA", "GITHUB_RUN_ID", "LANE")}
(target / "revisions.json").write_text(json.dumps(revision, indent=2) + "\n", encoding="utf-8")
sums = [f"{sha256(path.read_bytes()).hexdigest()}  {path.name}" for path in sorted(target.iterdir())]
(target / "SHA256SUMS.txt").write_text("\n".join(sums) + "\n", encoding="ascii")
