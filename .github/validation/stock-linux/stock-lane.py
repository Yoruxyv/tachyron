"""Run one approved stock Linux lane without leaking private command output."""
from hashlib import sha256
from http.client import HTTPConnection
import json
import os
from pathlib import Path
import re
import subprocess
import sys
from time import monotonic, sleep

from PIL import Image

from scripts import compose_launch
from scripts import deployment_ownership as ownership
from scripts import compose_preflight
from runner import Blocked, image_inventory, list_inventory, require

PREFIX = "/api/distributed/v1"
ORIGIN = "http://127.0.0.1:8000"
LABEL = "com.docker.compose.project"
DOCKER = ("docker", "--context", "default")
DATASET = Path("datasets/example")
LANES = {
    "guide-batch": ("batch", ()),
    "guide-stream": ("stream", ()),
    "batch-fourth": ("batch", ("--storage-fourth",)),
    "batch-fourth-topology": ("batch", ("--storage-fourth", "--topology")),
}
REPORT = {"steps": []}

def execute(*args, stage, env=None, timeout=45, source=None):
    try:
        result = subprocess.run(args, input=source, capture_output=True, timeout=timeout, env=env,
                                text=True, check=False)
    except (OSError, subprocess.TimeoutExpired) as exc:
        REPORT["steps"].append({"stage": stage, "status": type(exc).__name__})
        raise Blocked(stage) from exc
    tags = re.findall(r"(?m)^(?:PASS|WARNING|UNKNOWN|BLOCKER) [a-z-]+(?=:)", result.stdout)
    REPORT["steps"].append({"stage": stage, "exit": result.returncode, "diagnostics": tags})
    require(result.returncode == 0, stage)
    return result.stdout.strip()

def docker(*args, stage="docker-observation", env=None, timeout=45, source=None):
    return execute(*DOCKER, *args, stage=stage, env=env, timeout=timeout, source=source)

def project_resources(project):
    scope = ["--filter", f"label={LABEL}={project}"]
    return {
        "container": sorted(docker("container", "ls", "--all", "--no-trunc", "--quiet", *scope).splitlines()),
        "volume": sorted(docker("volume", "ls", "--quiet", *scope).splitlines()),
        "network": sorted(docker("network", "ls", "--no-trunc", "--quiet", *scope).splitlines()),
    }

def volume_ids(names):
    if not names:
        return []
    rows = docker("volume", "inspect", "--format", '[{{json .Name}},{{json .CreatedAt}}]', *names)
    return sorted(json.loads(row) for row in rows.splitlines())

def identities(project):
    resources = project_resources(project)
    return {**resources, "volume_creation": volume_ids(resources["volume"])}

def read_json(path, token, *, post=False, expected=200):
    headers = {"Authorization": f"Bearer {token}", "X-Tachyron-Request": "1", "Origin": ORIGIN}
    connection = HTTPConnection("127.0.0.1", 8000, timeout=8)
    try:
        connection.request("POST" if post else "GET", PREFIX + path, headers=headers)
        reply = connection.getresponse()
        require(reply.status == expected, "unexpected-distributed-api-status")
        return reply.getheader("ETag"), reply.read(2**20)
    finally:
        connection.close()

def fourth_output(private, compose, env, project, evidence, baseline):
    # Use the actual mounted private credential only through an in-memory HTTP header.
    token = (private / "operator.token").read_text(encoding="ascii").strip()
    container = docker(*compose, "ps", "--no-trunc", "-q", "db4", env=env,
                       stage="identify-fourth-storage")
    require(re.fullmatch("[a-f0-9]{64}", container), "fourth-storage-container-missing")
    networks = json.loads(docker("container", "inspect", "--format", "{{json .NetworkSettings.Networks}}", container))
    address = networks[project + "_storage"]["IPAddress"]
    ring_deadline = monotonic() + 90
    while monotonic() < ring_deadline:
        ring = docker(*compose, "exec", "-T", "db1", "nodetool", "status", env=env,
                      stage="read-fourth-storage-ring", timeout=40)
        if any(line.split()[:2] == ["UN", address] for line in ring.splitlines()):
            break
        sleep(2)
    else:
        raise Blocked("fourth-storage-not-up-normal")
    _, body = read_json("/summary", token)
    summary = json.loads(body)
    require(summary["mode"] == "batch" and summary["state"] == "idle", "batch-not-idle")
    workload = summary["batch_id"]
    require(re.fullmatch(r"[0-9a-f]{32}|[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}", workload),
            "unrecognized-batch-id")
    read_json("/start", token, post=True, expected=202)
    deadline = monotonic() + 100
    while monotonic() < deadline:
        _, body = read_json("/summary", token)
        summary = json.loads(body)
        if summary["state"] == "completed":
            break
        require(summary["state"] not in {"failed", "cancelled"}, "batch-workload-failed")
        sleep(2)
    else:
        raise Blocked("batch-terminal-timeout")
    require(set(summary["enrolled"]) == {"worker1", "worker2"}, "unexpected-worker-enrollment")
    require(summary["states"].get("succeeded") == 2 and sum(summary["states"].values()) == 2,
            "unexpected-terminal-task-roster")
    rows = []
    for ordinal, source in enumerate(("blue.jpg", "red.png")):
        etag, downloaded = read_json(f"/results/{workload}/{ordinal}", token)
        digest = sha256(downloaded).hexdigest()
        require(etag == '"sha256-' + digest + '"', "fourth-lane-result-digest")
        filename = evidence / f"fourth-task-{ordinal}.png"
        filename.write_bytes(downloaded)
        with Image.open(filename) as image, Image.open(DATASET / source) as original:
            require(image.mode == "L" and image.size == (256, 256) and image.format == "PNG",
                    "fourth-lane-result-shape")
            pixels = sha256(image.tobytes()).hexdigest()
            require(image.getextrema() == (original.convert("L").getpixel((0, 0)),) * 2
                    and pixels == baseline[source],
                    "fourth-lane-result-pixels")
        rows.append({"ordinal": ordinal, "sha256": digest, "pixel_sha256": pixels})
    REPORT["fourth_node"] = {"container_id": container, "up_normal": True, "workload_id": workload,
                             "enrolled": summary["enrolled"], "terminal_counts": summary["states"], "outputs": rows}

def verify_private_read(compose, env, mode, model):
    service = "coordinator" if mode == "batch" else "consumer"
    verified = []
    for name in (service, "worker1", "worker2"):
        identity = docker(*compose, "ps", "--no-trunc", "-q", name, env=env,
                          stage="identify-private-bind-service")
        require(re.fullmatch("[a-f0-9]{64}", identity), "private-bind-service-missing")
        mounts = json.loads(docker("container", "inspect", "--format", "{{json .Mounts}}", identity))
        actual = {entry["Destination"]: entry for entry in mounts}
        for expected in model["services"][name].get("volumes", []):
            if expected["type"] != "bind":
                continue
            mounted = actual.get(expected["target"], {})
            require(mounted.get("Type") == "bind" and mounted.get("RW") is False
                    and expected.get("read_only")
                    and Path(mounted["Source"]).resolve() == Path(expected["source"]).resolve(),
                    "private-bind-mismatch")
            verified.append({"service": name, "target": expected["target"], "read_only": True})
    require(any(mount["target"] == "/run/operator-token" for mount in verified), "operator-bind-missing")
    deny = """from pathlib import Path
try:
    with Path('/run/operator-token').open('rb') as token:
        token.read(1)
except PermissionError:
    raise SystemExit(0) from None
raise SystemExit(1)
"""
    docker(*compose, "exec", "-T", "--user", "10002", service, "/app/.venv/bin/python", "-c", deny,
           env=env, stage="unrelated-uid-denied")
    REPORT["private_read"] = {"uid_10001": "launcher-startup-probe", "mounts": verified,
                              "uid_10002_operator_token": "permission-denied"}

def verify_broker(compose, env, evidence, phase):
    probe = Path(__file__).with_name("guide-broker.py").read_text(encoding="utf-8")
    broker = json.loads(docker(*compose, "exec", "-T", "consumer", "/app/.venv/bin/python", "-",
                               env=env, stage=f"direct-broker-{phase}", source=probe))
    browser = json.loads((evidence / f"{phase}.json").read_text(encoding="utf-8"))
    audit = browser["pendingAudit" if phase == "initial" else "terminalAudit"]
    fields = ("first_sequence", "through_sequence", "broker_records", "inventory")
    (evidence / f"{phase}-broker.json").write_text(json.dumps(broker, indent=2) + "\n", encoding="utf-8")
    require(all(broker[field] == audit[field] for field in fields), f"broker-audit-mismatch-{phase}")

def sequential_baseline(root):
    output = root / "sequential-baseline"
    result = json.loads(execute(
        sys.executable, "-m", "tachyron.cli", str(DATASET), "--output", str(output),
        "--operation", "resize-grayscale-v1", "--width", "256", "--height", "256",
        stage="run-independent-sequential-baseline",
    ))
    require(result["succeeded"] == 2 and not result["failed"], "sequential-fixture-results")
    pixels = {}
    for row in result["outcomes"]:
        filename = row["output_name"]
        require(Path(filename).name == filename, "unrecognized-sequential-output")
        with Image.open(output / filename) as image:
            require(image.mode == "L" and image.size == (256, 256) and image.format == "PNG",
                    "sequential-image-shape")
            pixels[row["relative_path"]] = sha256(image.tobytes()).hexdigest()
    require(set(pixels) == {"blue.jpg", "red.png"}, "unrecognized-sequential-fixture")
    return pixels

def verify_guide_pixels(evidence, phase, mode, baseline):
    browser = json.loads((evidence / f"{phase}.json").read_text(encoding="utf-8"))
    results = {row["source"]: row["pixelSha256"] for row in browser["results"]}
    expected = baseline if mode == "batch" else {"red.png": baseline["red.png"]}
    require(browser["passed"] and results == expected, f"sequential-pixel-mismatch-{phase}")

def verify_cleanup(project, compose, env, plan, model):
    observed = project_resources(project)
    container_ids = set(observed["container"])
    require(set(observed["volume"]) <= ownership.expected_names(model, "volumes"),
            "unexpected-volume-cleanup-scope")
    network_names = ownership.expected_names(model, "networks")
    for identity in observed["container"]:
        labels = json.loads(docker("container", "inspect", "--format", "{{json .Config.Labels}}", identity))
        require(labels[LABEL] == project
                and labels["com.docker.compose.service"] in model["services"]
                and Path(labels["com.docker.compose.project.working_dir"]).resolve() == Path.cwd().resolve()
                and labels["com.docker.compose.project.config_files"].split(",") == list(map(str, plan.files)),
                "unexpected-container-cleanup-scope")
    for identity in observed["network"]:
        network, = json.loads(docker("network", "inspect", identity))
        require(network["Name"] in network_names and network["Labels"].get(LABEL) == project
                and set(network["Containers"] or {}) <= container_ids, "unexpected-network-cleanup-scope")
    for name in observed["volume"]:
        attached = set(docker("container", "ls", "-aq", "--no-trunc", "--filter", f"volume={name}").splitlines())
        require(attached <= container_ids, "foreign-volume-attachment")
    if any(observed.values()):
        docker(*compose, "down", "--volumes", "--timeout", "20", env=env, stage="dispose-owned-fixture", timeout=145)
    require(not any(project_resources(project).values()), "fixture-resources-remain")

def main():
    evidence = Path(os.environ["EVIDENCE"])
    report_path = evidence / "lane.json"
    try:
        runner = json.loads((evidence / "runner.json").read_text(encoding="utf-8"))
        require(runner["status"] == "qualified", "runner-not-qualified")
        require(runner["product_sha"] == os.environ["PRODUCT_SHA"], "unverified-product-revision")
        lane = os.environ["LANE"]
        mode, extras = LANES[lane]
        project = f"tachyron-stock-{os.environ['GITHUB_RUN_ID']}-{lane}"
        require(re.fullmatch(r"tachyron-stock-[0-9]+-[a-z0-9-]{1,34}", project), "invalid-fixture-project")
        root = evidence.parent
        dataset = DATASET.resolve()
        private = root / "private"
        dataset.parent.mkdir(mode=0o700, exist_ok=True)
        dataset.mkdir(mode=0o700)
        Path("results").mkdir(mode=0o700, exist_ok=True)
        Image.new("RGB", (12, 8), "red").save(dataset / "red.png")
        Image.new("RGB", (8, 12), "blue").save(dataset / "blue.jpg")
        # Grant service UID just enough access to the synthetic input path.
        execute("setfacl", "-m", "u:10001:--x", str(dataset.parent), stage="restrict-fixture-traversal")
        execute("setfacl", "-m", "u:10001:r-x", str(dataset), stage="allow-dataset-list-read")
        for path in sorted(dataset.iterdir()):
            execute("setfacl", "-m", "u:10001:r--", str(path), stage="allow-worker-fixture-read")
        arguments = ["--mode", mode, "--project", project, "--config-dir", str(private), *extras]
        _, plan, _, _ = compose_launch.parse(["start", *arguments])
        before = list_inventory(docker)
        images = set(image_inventory(docker))
        baseline = sequential_baseline(root)
        REPORT.update({
            "product_sha": runner["product_sha"], "harness_sha": runner["harness_sha"],
            "lane": lane, "project": project, "profiles": list(plan.profiles), "selection": list(extras),
            "compose_sha256": {path.name: runner["compose_sha256"][path.name] for path in plan.files},
            "input_sha256": {item.name: sha256(item.read_bytes()).hexdigest() for item in sorted(dataset.iterdir())},
            "sequential_pixel_sha256": baseline,
            "unrelated_baseline": before,
        })
        require(not any(project_resources(project).values()), "fixture-project-already-exists")
        receipt = Path.home() / ".tachyron-deployments" / (project + ".json")
        require(not receipt.exists(), "fixture-receipt-already-exists")
        model = None
        launch = (sys.executable, "-m", "scripts.compose_launch")
        try:
            input_path = dataset if mode == "batch" else dataset / "red.png"
            execute(*launch, "prepare", *arguments, "--input", str(input_path), stage="prepare")
            settings = compose_launch.interpolation(plan)
            model = compose_preflight.render(compose_preflight.docker_client(), plan, settings=settings)
            compose, env = compose_preflight.compose_command(plan, settings)
            execute(sys.executable, "-m", "scripts.compose_preflight", "--mode", mode,
                    "--project", project, "--observability", "--env-file", str(private / "compose.env"),
                    *extras, stage="preflight")
            execute(*launch, "start", *arguments, stage="start", timeout=730)
            REPORT["running"] = identities(project)
            verify_private_read(compose, env, mode, model)
            if lane.startswith("guide-"):
                browser = Path(__file__).with_name("guide-browser.cjs")
                browser_args = (str(browser), str(Path.cwd()), mode)
                execute("node", *browser_args, "initial", project, str(private), str(evidence),
                        stage="guide-browser-initial", timeout=260)
                verify_guide_pixels(evidence, "initial", mode, baseline)
                if mode == "stream":
                    verify_broker(compose, env, evidence, "initial")
                execute(*launch, "stop", *arguments, stage="guide-stop", timeout=400)
                execute(*launch, "status", *arguments, stage="guide-stopped-status")
                REPORT["stopped"] = identities(project)
                require(REPORT["running"] == REPORT["stopped"], "stopping-changed-fixture-identities")
                execute(*launch, "resume", *arguments, stage="guide-resume", timeout=735)
                REPORT["resumed"] = identities(project)
                require(REPORT["running"] == REPORT["resumed"], "resume-changed-fixture-identities")
                execute("node", *browser_args, "resumed", project, str(private), str(evidence),
                        stage="guide-browser-resumed", timeout=260)
                verify_guide_pixels(evidence, "resumed", mode, baseline)
                if mode == "stream":
                    verify_broker(compose, env, evidence, "resumed")
            else:
                fourth_output(private, compose, env, project, evidence, baseline)
            execute(*launch, "stop", *arguments, stage="final-scoped-stop", timeout=400)
            execute(*launch, "status", *arguments, stage="final-stopped-status")
            REPORT["final_stopped"] = identities(project)
            require(REPORT["running"] == REPORT["final_stopped"], "final-stop-changed-fixture-identities")
        finally:
            if model is not None:
                verify_cleanup(project, compose, env, plan, model)
            REPORT["unrelated_after"] = list_inventory(docker)
            require(REPORT["unrelated_after"] == before, "unrelated-inventory-changed")
            after_images = set(image_inventory(docker))
            REPORT["named_image_additions"] = sorted(after_images - images)
            require(images <= after_images, "existing-images-changed")
        REPORT["status"] = "passed"
        print(f"Stock lane {lane} passed.")
    except (Blocked, KeyError, TypeError, ValueError, OSError) as exc:
        REPORT["status"] = "failed"
        REPORT["diagnostic"] = str(exc) if isinstance(exc, Blocked) else type(exc).__name__
        print(f"Stock lane failed: {REPORT['diagnostic']}")
        return 1
    finally:
        report_path.write_text(json.dumps(REPORT, indent=2) + "\n", encoding="utf-8")
    return 0

if __name__ == "__main__":
    raise SystemExit(main())
