"""Hosted acceptance-only harness for the exact stock smoke and cleanup."""
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import signal
import subprocess
import sys
from time import monotonic, sleep
from uuid import uuid4

from scripts import compose_smoke as stock

LABEL = "com.docker.compose.project"
BASE = ("python:3.13.18-slim-trixie@sha256:"
        "168d3a5d10f2152f8e8d77b6843ac82c22a846cfefeef7afdf9aa630404e82a7")
PIN = "eb417251dd78f0ed427634217840d6fc6c234058"


def write(path, value):
    temporary = path.with_suffix(path.suffix + ".tmp")
    temporary.write_text(json.dumps(value, indent=2) + "\n", encoding="utf-8")
    temporary.replace(path)


def read(path):
    return json.loads(path.read_bytes())


def inventory(project=None):
    scope = ("--filter", f"label={LABEL}={project}") if project else ()
    return {
        "container": sorted(stock.docker("container", "ls", "-aq", "--no-trunc", *scope).splitlines()),
        "network": sorted(stock.docker("network", "ls", "-q", "--no-trunc", *scope).splitlines()),
        "volume": sorted(stock.docker("volume", "ls", "-q", *scope).splitlines()),
    }

def named_images():
    rows = stock.docker("image", "ls", "--no-trunc", "--digests", "--format", "{{json .}}")
    return sorted({(item["Repository"], item["Tag"], item["ID"], item["Digest"])
                   for line in rows.splitlines() if (item := json.loads(line))["Repository"] != "<none>"})


def check(condition, message):
    stock.require(condition, message)


def init(root):
    check(os.environ.get("GITHUB_ACTIONS") == "true"
          and os.environ.get("GITHUB_REPOSITORY") == "Yoruxyv/tachyron"
          and os.environ.get("RUNNER_ARCH") == "X64", "Unexpected host for disposable fixtures")
    check(subprocess.check_output(["git","rev-parse","HEAD"], text=True).strip() == PIN,
          "Unexpected product revision")
    check(stock.docker("context", "show") == "default"
          and stock.docker("context", "inspect", "default", "--format", "{{.Endpoints.docker.Host}}")
          == "unix:///var/run/docker.sock"
          and not any(os.environ.get(var) for var in ("DOCKER_HOST","DOCKER_CONTEXT","DOCKER_TLS_VERIFY")),
          "Unexpected Docker endpoint")
    root.mkdir(mode=0o700)
    before = inventory()
    name = "tachyron-smoke-neighbor-" + uuid4().hex
    stock.docker("pull", "--platform", "linux/amd64", BASE, timeout=135)
    network = stock.docker("network", "create", "--label", f"{LABEL}={name}", name)
    volume = stock.docker("volume", "create", "--label", f"{LABEL}={name}", name)
    container = stock.docker("container", "create", "--label", f"{LABEL}={name}", "--name", name,
                             "--network", name, "--mount", f"type=volume,src={volume},dst=/sentinel",
                             "--entrypoint", "/bin/true", BASE)
    sentinel = {"container": [container], "volume": [volume], "network": [network]}
    check(inventory(name) == sentinel, "Unrelated sentinel identity differs")
    write(root/"baseline.json", {"original": before, "baseline": inventory(), "images": named_images(),
                                 "canary": name, "sentinel": sentinel, "product": PIN,
                                 "harness": os.environ["GITHUB_SHA"],
                                 "engine": stock.docker("version", "--format", "{{.Server.Version}}"),
                                 "compose": stock.docker("compose", "version", "--short"),
                                 "smoke_sha256": sha256(Path("scripts/compose_smoke.py").read_bytes()).hexdigest(),
                                 "compose_sha256": sha256(Path("compose.yaml").read_bytes()).hexdigest(),
                                 "workflow_sha256": sha256(Path(".github/workflows/docker-compose-smoke.yml").read_bytes()).hexdigest()})


def owned(evidence, compose):
    project = (evidence/"project.txt").read_text(encoding="ascii").strip()
    check(re.fullmatch(r"tachyron-smoke-[a-f0-9]{32}", project), "Invalid smoke project")
    resources = inventory(project)
    ids = resources["container"]
    status = {}
    for identity in ids:
        row, = json.loads(stock.docker("container", "inspect", identity))
        labels = row["Config"]["Labels"]
        service = labels["com.docker.compose.service"]
        check(labels[LABEL] == project and service in {"backend","dashboard"}
              and labels["com.docker.compose.project.config_files"] == compose[2]
              and Path(labels["com.docker.compose.project.working_dir"]).resolve() == Path.cwd(),
              "Unexpected smoke container")
        status[service] = row["State"]["Status"]
    for identity in resources["network"]:
        row, = json.loads(stock.docker("network", "inspect", identity))
        check(row["Name"] in {project+"_default",project+"_api"} and not set(row["Containers"] or {})-set(ids),
              "Unexpected smoke network or peer")
    check(resources["volume"] == [project+"_state"] and len(ids) == len(resources["network"]) == 2,
          "Unexpected smoke resources")
    attached = stock.docker("container", "ls", "-aq", "--no-trunc",
                            "--filter", f"volume={project}_state").splitlines()
    check(set(attached) <= set(ids), "Unexpected smoke volume attachment")
    images = [row for row in named_images() if row[0].startswith(project+"-")]
    check({row[0] for row in images} == {project+"-backend", project+"-dashboard"},
          "Expected two built smoke images")
    return {"project": project, "resources": resources, "services": status, "images": images}


def failure(evidence):
    measure = stock.read_manual

    def mismatch(compose, run_id):
        observed = measure(compose, run_id)
        expected = stock.expected_pixels()
        outputs = observed["outputs"]
        check(observed["receipt"]["state"] == "COMPLETED"
              and outputs == [[f"{i}.png", "PNG", "L", list(stock.SIZE), data.hex()]
                              for i, data in enumerate(expected)], "Unexpected pre-injection result")
        snapshot = owned(evidence, compose)
        altered = bytes([expected[0][0] ^ 1]) + expected[0][1:]
        outputs[0][4] = altered.hex()
        write(evidence/"before-cleanup.json", snapshot | {"injection": "one-pixel-in-readback",
              "before": sha256(expected[0]).hexdigest(), "after": sha256(altered).hexdigest()})
        return observed

    stock.read_manual = mismatch
    stock.run(evidence)


def fixture(evidence):
    gateway = stock.verify_gateway

    def hold():
        gateway()
        project = (evidence/"project.txt").read_text().strip()
        compose = ("compose", "-f", str(stock.COMPOSE_FILE), "-p", project)
        stock.docker(*compose, "stop", "--timeout", "10", "dashboard", timeout=20)
        snapshot = owned(evidence, compose)
        check(snapshot["services"] == {"backend":"running","dashboard":"exited"},
              "Cancellation checkpoint is not live-backed and partially stopped")
        stock.require(not (evidence/"cleanup.txt").exists(), "Cleanup marker is already present")
        write(evidence/"before-cleanup.json", snapshot)
        while True:
            sleep(1)

    stock.verify_gateway = hold
    stock.run(evidence)


def process_state(pid):
    try:
        fields = Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()
    except FileNotFoundError:
        return None
    return fields[0], fields[19]


def start(root, evidence):
    with (root/"driver.log").open("xb") as log:
        child = subprocess.Popen([sys.executable, __file__, "fixture", str(root)],
                                 stdin=subprocess.DEVNULL, stdout=log, stderr=log,
                                 start_new_session=True)
    state = process_state(child.pid)
    check(state is not None, "Smoke child did not start")
    write(root/"process.json", {"pid": child.pid, "start": state[1]})
    deadline = monotonic() + 600
    while monotonic() < deadline and child.poll() is None:
        if (evidence/"before-cleanup.json").is_file():
            snapshot = read(evidence/"before-cleanup.json")
            write(root/"cancel-ready.json", {"snapshot": snapshot, "run_id": os.environ["GITHUB_RUN_ID"]})
            return
        sleep(1)
    raise RuntimeError("No live cancellation checkpoint within the deadline")


def quiesce(root, reason):
    marker = root/"process.json"
    if not marker.exists():
        return
    identity = read(marker)
    pid, started = identity["pid"], identity["start"]
    state = process_state(pid)
    killed = bool(state and state[1] == started and state[0] != "Z")
    if killed:
        os.kill(pid, signal.SIGKILL)
        deadline = monotonic() + 5
        while (state := process_state(pid)) and state[1] == started and state[0] != "Z":
            check(monotonic() < deadline, "Smoke writer did not stop")
            sleep(0.1)
    write(root/f"quiesce-{reason}.json", {"disposition":"killed" if killed else "already-exited"})


def wait_for_cancel(root):
    def interrupt(signum, _frame):
        quiesce(root, signal.Signals(signum).name)
        raise SystemExit(130)
    signal.signal(signal.SIGTERM, interrupt)
    signal.signal(signal.SIGINT, interrupt)
    deadline = monotonic() + 120
    while monotonic() < deadline:
        sleep(1)
    raise RuntimeError("An external workflow cancellation did not arrive")


def seal(root, evidence, mode, cancelled):
    original = read(root/"baseline.json")
    project = (evidence/"project.txt").read_text().strip()
    before = read(evidence/"before-cleanup.json")
    after = inventory()
    remaining = inventory(project)
    images = named_images()
    check(before["project"] == project and not any(remaining.values()), "Owned resources remain")
    check(after == original["baseline"] and inventory(original["canary"]) == original["sentinel"],
          "Unrelated inventory changed")
    check({tuple(row) for row in original["images"]} <= set(images)
          and not any(row[0].startswith(project+"-") for row in images), "Unrelated or owned image mismatch")
    if mode == "failure":
        wanted = {"cleanup.txt", "status.log", "containers.log", "evidence.json"}
        check("Manual published PNGs did not match the independent reference"
              in (root/"driver.log").read_text(), "Unexpected smoke failure")
        check(before["injection"] == "one-pixel-in-readback" and before["before"] != before["after"],
              "Missing controlled result mismatch")
        check(not (evidence/"interrupted.log").exists(), "Fallback ran after ordinary cleanup")
    else:
        wanted = {"interrupted.log"}
        check(cancelled == "true", "Run did not receive actual GitHub Actions cancellation")
        check((root/"quiesce-fallback.json").is_file(), "Smoke process was not quiesced or checked")
        check(not (evidence/"cleanup.txt").exists(), "Stock fallback was not required")
    check(all((evidence/name).stat().st_size > 0 for name in wanted), "Required smoke diagnostics absent")
    canary = original["sentinel"]
    stock.docker("container", "rm", *canary["container"])
    stock.docker("network", "rm", *canary["network"])
    stock.docker("volume", "rm", *canary["volume"])
    check(inventory() == original["original"], "Sentinel cleanup did not restore original inventory")
    safety = re.compile(rb"(?i)(authorization:\s*bearer|-----begin [^\n]*private key|gh[pousr]_[a-z0-9]{30,})")
    allowed = wanted | {"before-cleanup.json","project.txt"}
    check({path.name for path in evidence.iterdir()} == allowed, "Unexpected evidence attachment")
    for name in allowed:
        path = evidence/name
        check(path.is_file() and not path.is_symlink() and path.stat().st_size < 2**20 and
              not safety.search(path.read_bytes()), "Unsanitized or oversized attachment")
    signal_evidence = {path.stem: read(path) for path in root.glob("quiesce-*.json")}
    write(evidence/"acceptance.json", original | {"mode":mode, "cancelled":cancelled == "true",
          "scope_after":remaining, "after_smoke":after, "final_inventory":inventory(),
          "images_after_smoke":images,
          "quiescence":signal_evidence, "status":"passed"})
    manifest = [f"{sha256(path.read_bytes()).hexdigest()}  {path.name}" for path in sorted(evidence.iterdir())]
    (evidence/"SHA256SUMS.txt").write_text("\n".join(manifest) + "\n", encoding="ascii")


if __name__ == "__main__":
    action, location, *args = sys.argv[1:]
    scratch = Path(location)
    evidence = scratch.parent/"compose-smoke"
    if action == "init":
        init(scratch)
    elif action == "failure":
        failure(evidence)
    elif action == "fixture":
        fixture(evidence)
    elif action == "start":
        start(scratch, evidence)
    elif action == "wait":
        wait_for_cancel(scratch)
    elif action == "quiesce":
        quiesce(scratch, "fallback")
    elif action == "seal":
        seal(scratch, evidence, *args)
    else:
        raise SystemExit("Unknown controlled smoke phase")
