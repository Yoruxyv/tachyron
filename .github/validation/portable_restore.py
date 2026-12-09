# Copyright (c) 2026 Hans Valerie
"""Verify stock standalone deployment recovery on an isolated Linux engine."""

import json
import os
import re
import shutil
import base64
import subprocess
import sys

import time
from contextlib import contextmanager
from hashlib import sha256
from http.client import HTTPConnection
from pathlib import Path
from uuid import UUID, uuid4


from scripts import compose_smoke as smoke
from scripts.compose_launch import interpolation
from scripts.compose_preflight import Docker, Selection, compose_command, dashboard_port, version
from scripts.deployment_ownership import expected_names, network_identifiers, volume_fingerprints

PRODUCT = Path.cwd()
EVIDENCE = Path(os.environ["EVIDENCE"])
LABEL = "com.docker.compose.project"
CAMPAIGN_LABEL = "org.tachyron.stock-validation"
REVISION = os.environ["PRODUCT_SHA"]

run_id = uuid4().hex[:12]
report = {
    "requested_revision": REVISION,
    "stages": [],
    "acceptance": {"standalone": {"outcome": "not-run", "checks": {}}},
}

FIXED_ERRORS = {
    "address-pool-exhausted": "all predefined address pools have been fully subnetted",
    "port-conflict": "address already in use",
    "disk-exhausted": "no space left on device",
    "permission-denied": "permission denied",
    "build-failed": "failed to solve",
    "unhealthy": "is unhealthy",
    "docker-unreachable": "cannot connect to the docker daemon",
}


class ValidationFailure(RuntimeError):
    """A fixed stage or contract identifier, without tool or credential output."""


def require(condition, code):
    if not condition:
        raise ValidationFailure(code)


def sha(payload):
    return sha256(payload).hexdigest()


def digest(value):
    return sha(json.dumps(value, sort_keys=True).encode())


def save():
    (EVIDENCE / "acceptance.json").write_text(json.dumps(report, indent=2) + "\n")


def record(**data):
    with (EVIDENCE / "commands.jsonl").open("a", encoding="utf-8") as stream:
        stream.write(json.dumps(data, sort_keys=True) + "\n")


@contextmanager
def stage(name):
    observed = {"name": name, "outcome": "running"}
    report["stages"].append(observed)
    save()
    start = time.monotonic()
    print(name, flush=True)
    try:
        yield
    except BaseException as error:
        observed["outcome"] = "failed"
        observed["diagnostic"] = str(error) if isinstance(error, ValidationFailure) else type(error).__name__
        raise
    else:
        observed["outcome"] = "passed"
    finally:
        observed["seconds"] = round(time.monotonic() - start, 2)
        save()


def clean_arg(value):
    return str(value).replace(str(PRODUCT), "$PRODUCT").replace(os.environ["RUNNER_TEMP"], "$RUNNER_TEMP")


def result_record(args, result, seconds):
    raw = (result.stdout + result.stderr).lower()
    diagnostics = [
        " ".join(line.split()[:2]).rstrip(":")
        for line in result.stdout.splitlines()
        if re.match(r"^(PASS|BLOCKER|UNKNOWN|WARNING) [a-z-]+:", line)
    ]
    record(
        command=[clean_arg(arg) for arg in args],
        exit_code=result.returncode,
        seconds=round(seconds, 2),
        diagnostics=diagnostics,
        error_categories=[key for key, pattern in FIXED_ERRORS.items() if pattern in raw],
    )


def command(*args, env=None, timeout=30, source=None, expected=0, diagnostic="command-failed"):
    argv = list(map(str, args))
    start = time.monotonic()
    try:
        process = subprocess.run(
            argv, cwd=PRODUCT, env=env, capture_output=True, text=True, input=source,
            encoding="utf-8", errors="replace", timeout=timeout, check=False,
        )
    except subprocess.TimeoutExpired:
        record(command=list(map(clean_arg, argv)), exit_code=None, timed_out=True)
        raise ValidationFailure(diagnostic + "-timeout") from None
    result_record(argv, process, time.monotonic() - start)
    if expected is not None:
        require(process.returncode == expected, diagnostic)
    return process.stdout


def docker(*args, **kwargs):
    return command("docker", *args, **kwargs).strip()


def engine_inventory():
    commands = {
        "container": ["--all", "--no-trunc"],
        "volume": [],
        "network": ["--no-trunc"],
    }
    return {
        kind: sorted(docker(kind, "ls", *options, "--quiet").splitlines())
        for kind, options in commands.items()
    }


def inventory_summary(items):
    return {kind: {"count": len(ids), "sha256": digest(sorted(ids))} for kind, ids in items.items()}


def scoped_resources(project):
    return {
        kind: docker(kind, "ls", *options, "--quiet", "--filter", f"label={LABEL}={project}").splitlines()
        for kind, options in {"container": ["--all", "--no-trunc"], "volume": [], "network": ["--no-trunc"]}.items()
    }


def compose_hashes():
    paths = command("git", "ls-files", "compose*.yaml").splitlines()
    require(bool(paths), "compose-files-missing")
    return {name: sha((PRODUCT / name).read_bytes()) for name in paths}


STOCK_HASHES = json.loads(Path(__file__).with_name("stock-compose-sha256.json").read_text())


def bootstrap():
    require(sys.platform == "linux", "runner-is-not-native-linux")
    actual = command("git", "rev-parse", "HEAD").strip()
    report["tested_revision"] = actual
    require(actual == REVISION, "reviewed-revision-mismatch")
    command("git", "diff", "--exit-code", "HEAD", "--")
    report["compose_sha256"] = compose_hashes()
    require(report["compose_sha256"] == STOCK_HASHES, "stock-compose-hash-mismatch")
    info_line = docker(
        "info", "--format",
        '[{{json .OSType}},{{json .Architecture}},{{json .NCPU}},{{json .MemTotal}},{{json .DockerRootDir}}]',
    )
    system, arch, docker_cpu, docker_ram, docker_root = json.loads(info_line)
    host_ram = int(re.search(r"(?m)^MemTotal:\s+(\d+)", Path("/proc/meminfo").read_text())[1]) * 1024
    disk_line = command("sudo", "-n", "df", "-PB1", docker_root).splitlines()[-1]
    engine_disk = int(disk_line.split()[3])
    free_checkout = shutil.disk_usage(PRODUCT).free
    docker_version = docker("version", "--format", "{{.Server.Version}}")
    compose_version = docker("compose", "version", "--short")
    port = dashboard_port()
    report["runner"] = {
        "host_cpus": len(os.sched_getaffinity(0)), "host_ram_bytes": host_ram,
        "docker_cpus": docker_cpu, "docker_ram_bytes": docker_ram,
        "checkout_free_bytes": free_checkout, "docker_free_bytes": engine_disk,
        "docker_version": docker_version, "compose_version": compose_version,
        "engine_platform": [system, arch], "dashboard_port": port,
        "uid": os.getuid(),
        "cpu_note": "Synthetic workloads run sequentially. Per-service CPU caps are ceilings and may sum above engine CPUs.",
    }
    save()
    require(system == "linux" and arch in {"x86_64", "amd64"}, "unsupported-docker-platform")
    require(version(docker_version) >= (28, 0, 0) and version(compose_version) >= (2, 0, 0), "unsupported-docker-version")
    require(min(len(os.sched_getaffinity(0)), docker_cpu) >= 4, "runner-cpu-too-small")
    require(min(host_ram, docker_ram) >= 12 * 2**30, "runner-memory-too-small")
    require(min(free_checkout, engine_disk) >= 8 * 2**30, "runner-disk-too-small")
    require(port == "free", "dashboard-port-unavailable")
    before = engine_inventory()
    report["before"] = inventory_summary(before)
    require(not before["container"] and not before["volume"], "runner-engine-is-not-isolated")
    probes = []
    try:
        for index in range(2):
            name = f"tachyron-stock-{run_id}-pool-{index}"
            identifier = docker("network", "create", "--driver", "bridge", "--label", f"{CAMPAIGN_LABEL}={run_id}", name,
                                diagnostic="stock-default-address-pool-unavailable")
            probes.append(identifier)
        report["runner"]["simultaneous_default_bridge_allocations"] = len(probes)
    finally:
        for identifier in reversed(probes):
            data = json.loads(docker("network", "inspect", identifier))[0]
            require(data["Id"] == identifier and data["Labels"].get(CAMPAIGN_LABEL) == run_id, "probe-network-owner-mismatch")
            docker("network", "rm", identifier)
    require(inventory_summary(engine_inventory()) == report["before"], "capacity-probe-inventory-changed")




def selection(project):
    return Selection("standalone", project, False, False, False, None)


def compose(project):
    plan = selection(project)
    return compose_command(plan, interpolation(plan))


def launch(action, project, *, expected=0):
    return command(
        sys.executable, "-m", "scripts.compose_launch", action, "--project", project,
        timeout=600 if action in {"start", "resume"} else 145,
        expected=expected, diagnostic=f"launcher-{action}-failed",
    )


def backup(action, archive, *args, expected=0):
    return command(
        sys.executable, "-m", "scripts.compose_backup", action, "--archive", archive, *args,
        expected=expected, timeout=210, diagnostic=f"backup-{action}-unexpected-outcome",
    )


def api_request(path, *, status=200, body=None, headers=None, authorized=True):
    request = {"Origin": smoke.ORIGIN, "Sec-Fetch-Site": "same-origin", **(headers or {})}
    if authorized:
        request["X-Tachyron-Request"] = "1"
    method = "GET" if body is None else "POST"
    connection = HTTPConnection("127.0.0.1", 8000, timeout=10)
    try:
        connection.request(method, path, body, request)
        response = connection.getresponse()
        record(request=[method, path], status=response.status)
        require(response.status == status, "standalone-api-status-mismatch")
        return response.read()
    finally:
        connection.close()


def fixture_dataset(args, env):
    jpeg = base64.b64decode(docker(
        *args, "exec", "-T", "backend", "python", "-", env=env,
        source="import base64, io\nfrom PIL import Image\nb = io.BytesIO()\n"
               "Image.new('L', (8, 8), 128).save(b, 'JPEG')\n"
               "print(base64.b64encode(b.getvalue()).decode())\n",
    ), validate=True)
    inputs = {"0.png": smoke.png(smoke.COLORS[0]), "1.jpg": jpeg}
    metadata = {
        "schema_version": 1, "display_name": "Standalone recovery fixtures",
        "selection": {"mode": "whole-folder", "excluded_count": 0},
        "files": [
            {"part": f"file-{i}", "relative_path": name, "size_bytes": len(data), "sha256": sha(data)}
            for i, (name, data) in enumerate(inputs.items())
        ],
    }
    boundary = f"recovery-{uuid4().hex}"
    prefix = f"--{boundary}\r\nContent-Disposition: form-data; name=".encode()
    body = prefix + b'"metadata"\r\n\r\n' + json.dumps(metadata).encode() + b"\r\n"
    for i, (name, data) in enumerate(inputs.items()):
        disposition = f'"file-{i}"; filename="{name}"\r\n\r\n'.encode()
        body += prefix + disposition + data + b"\r\n"
    body += f"--{boundary}--\r\n".encode()
    receipt = json.loads(api_request(
        "/api/dataset-imports", status=201, body=body,
        headers={"Content-Type": f"multipart/form-data; boundary={boundary}",
                 "Idempotency-Key": str(uuid4()),
                 "X-Tachyron-Metadata-SHA256": sha(json.dumps(metadata).encode())},
    ))
    require(receipt["state"] == "READY", "mixed-format-import-incomplete")
    require(receipt["dataset"]["input_count"] == len(inputs), "mixed-format-import-count")
    report["fixture_sha256"] = {name: sha(data) for name, data in inputs.items()}
    return receipt


def file_evidence(args, env):
    return json.loads(docker(
        *args, "exec", "-T", "backend", "python", "-", env=env,
        source="""import json
from hashlib import sha256
from pathlib import Path
root = Path("/var/lib/tachyron")
paths = [path for path in (root / "results").rglob("*") if path.is_file()
         and path.suffix in {".png", ".json"}]
print(json.dumps({path.relative_to(root).as_posix(): sha256(path.read_bytes()).hexdigest()
                  for path in sorted(paths)}))
""",
    ))


def baseline(project):
    args, env = compose(project)
    smoke.require = require
    smoke.request = api_request
    smoke.docker = lambda *cmd, **opts: docker(*cmd, env=env, **opts)
    smoke.verify_gateway()
    receipt = fixture_dataset(args, env)
    dataset = receipt["dataset"]
    pixels = [smoke.expected_pixels()[0], bytes([128]) * (smoke.SIZE[0] * smoke.SIZE[1])]
    workload = {"dataset_id": dataset["dataset_id"], "operation": smoke.PIPELINE,
                "width": smoke.SIZE[0], "height": smoke.SIZE[1]}
    history = smoke.benchmark(workload, pixels)
    admitted = smoke.api("/api/operations", data={**workload, "mode": "manual", "workers": 1}, status=202)
    run = str(UUID(admitted["run_id"]))
    snapshot = smoke.completed(f"/api/operations/{run}")
    require(snapshot["progress"] == {
        "total": 2, "succeeded": 2, "failed": 0, "unknown": 0,
        "not_started": 0, "pending": 0,
    }, "manual-terminal-accounting")
    output = smoke.read_manual(tuple(args), run)
    expected = [[name, "PNG", "L", list(smoke.SIZE), data.hex()]
                for name, data in zip(("0.png", "1.jpg"), pixels, strict=True)]
    require(output["receipt"]["state"] == "COMPLETED" and output["outputs"] == expected,
            "manual-independent-pixels-mismatch")
    files = file_evidence(args, env)
    require(sum(name.endswith(".png") for name in files) >= 2 and any(name.endswith("/runs.json") for name in files), "published-output-or-benchmark-evidence-missing")
    report["baseline"] = {
        "dataset_sha256": digest(dataset), "import_receipt_sha256": digest(receipt),
        "history_sha256": digest(history), "execution_receipt_sha256": digest(output["receipt"]),
        "independent_pixels_sha256": digest(expected), "retained_files": files,
    }
    return receipt, history, run, output, files


def model(project):
    args, env = compose(project)
    return json.loads(docker(*args, "config", "--format", "json", "--no-path-resolution", env=env))


def ownership_snapshot(project, compose_model, phase):
    listed = scoped_resources(project)
    owned = frozenset(listed["container"])
    require(len(owned) == 2, "unexpected-project-container-count")
    path = Path.home() / ".tachyron-deployments" / f"{project}.json"
    raw = path.read_bytes()
    receipt = json.loads(raw)
    require(set(receipt) == {"resources", "selection"} and all(
        isinstance(value, str) and re.fullmatch("[a-f0-9]{64}", value) for value in receipt.values()
    ), "ownership-receipt-incomplete")
    client = Docker("docker")
    client.call = docker
    from scripts.deployment_ownership import require_exclusive_volumes
    require_exclusive_volumes(client, compose_model, owned)
    volumes = volume_fingerprints(client, expected_names(compose_model, "volumes"))
    networks = network_identifiers(client, expected_names(compose_model, "networks"), owned)
    records = json.loads(docker("container", "inspect", *sorted(owned)))
    states = {item["Config"]["Labels"]["com.docker.compose.service"]: item["State"] for item in records}
    require(set(states) == {"backend", "dashboard"}, "unexpected-scoped-services")
    require(all(state["Status"] == phase for state in states.values()), "unexpected-container-state")
    backend = states["backend"]
    if phase == "exited":
        require(backend["ExitCode"] in {0, 143} and backend["OOMKilled"] is False,
                "backend-shutdown-unconfirmed")
    return {
        "containers": sorted(owned), "named_volumes": sorted(listed["volume"]),
        "volume_sha256": digest(volumes), "networks": networks,
        "receipt_sha256": sha(raw), "backend_exit_code": backend["ExitCode"],
        "backend_oom": backend["OOMKilled"],
    }


def archive_snapshot(path):
    require(path.stat().st_uid == os.getuid() and path.stat().st_mode & 0o077 == 0,
            "archive-directory-access-open")
    require({p.name for p in path.iterdir()} == {"manifest.json", "state.bin"}, "archive-incomplete")
    result = {}
    for child in path.iterdir():
        info = child.stat()
        require(info.st_uid == os.getuid() and info.st_mode & 0o077 == 0 and info.st_nlink == 1,
                "archive-file-access-open")
        result[child.name] = sha(child.read_bytes())
    manifest = json.loads((path / "manifest.json").read_bytes())
    require(manifest["revision"] == REVISION and manifest["sha256"] == result["state.bin"],
            "archive-content-identity-mismatch")
    return result


IMAGE_FIELDS = ("Repository", "Tag", "ID", "Digest", "CreatedAt")
IMAGE_FORMAT = "{" + ",".join(
    f'"{name}":{{{{json .{name}}}}}' for name in IMAGE_FIELDS
) + "}"


def canonical_images(output):
    """Retain sorted references and immutable metadata from Docker's image listing."""
    images = []
    for line in output.splitlines():
        row = json.loads(line)
        image = {field: row[field] for field in IMAGE_FIELDS}
        require(all(isinstance(value, str) and value for value in image.values()),
                "invalid-image-inventory")
        require(re.fullmatch(r"sha256:[a-f0-9]{64}", image["ID"]), "invalid-image-id")
        images.append(image)
    return sorted(images, key=lambda image: tuple(image[field] for field in IMAGE_FIELDS))


def image_inventory():
    return canonical_images(docker("image", "ls", "--no-trunc", "--digests", "--format", IMAGE_FORMAT))


def verify_cleanup_item(kind, item, project, expected):
    labels = item["Config"]["Labels"] if kind == "container" else item["Labels"]
    require(labels.get(LABEL) == project, "cleanup-owner-mismatch")
    if kind == "container":
        service = labels.get("com.docker.compose.service")
        require(service in {"backend", "dashboard"} and item["Name"] == f"/{project}-{service}-1",
                "cleanup-service-outside-model")
        require(labels.get("com.docker.compose.project.working_dir") == str(PRODUCT)
                and labels.get("com.docker.compose.project.config_files") == str(PRODUCT / "compose.yaml"),
                "cleanup-container-outside-stock-checkout")
        return
    require(item["Name"] in expected[kind], "cleanup-resource-outside-model")


def clean_project(project, compose_model):
    resources = scoped_resources(project)
    expected = {
        kind: {spec["name"] for spec in compose_model.get(kind + "s", {}).values()}
        for kind in ("volume", "network")
    }
    inspected = {}
    for kind, identities in resources.items():
        if identities:
            inspected[kind] = json.loads(docker(kind, "inspect", *identities))
            for item in inspected[kind]:
                verify_cleanup_item(kind, item, project, expected)
    for item in inspected.get("network", []):
        require(set(item.get("Containers") or {}).issubset(resources["container"]),
                "cleanup-network-foreign-attachments")
    for item in inspected.get("container", []):
        if item["State"]["Running"]:
            docker("container", "stop", "--time", "20", item["Id"], timeout=30)
        docker("container", "rm", item["Id"])
    for item in inspected.get("volume", []):
        docker("volume", "rm", item["Name"])
    for item in inspected.get("network", []):
        docker("network", "rm", item["Id"])
    require(not any(scoped_resources(project).values()), "disposable-resources-left")


def read_recovered(project, original):
    receipt, history, run, output, files = original
    args, env = compose(project)
    smoke.docker = lambda *cmd, **opts: docker(*cmd, env=env, **opts)
    smoke.verify_gateway()
    require(receipt["dataset"] in smoke.api("/api/datasets"), "restored-dataset-mismatch")
    require(receipt == smoke.api(f"/api/dataset-imports/{receipt['operation_id']}"),
            "restored-import-receipt-mismatch")
    require(history == smoke.api(f"/api/benchmarks/{history['job']['id']}"),
            "restored-benchmark-history-mismatch")
    require(output == smoke.read_manual(tuple(args), run), "restored-execution-receipt-or-pixels-mismatch")
    require(files == file_evidence(args, env), "restored-results-byte-digests-mismatch")
    return {"catalog": True, "import_receipt": True, "history": True, "execution_receipt": True,
            "decoded_pixel_parity": True, "output_and_receipt_byte_parity": True}



def retain_synthetic_pngs(project, expected):
    args, env = compose(project)
    files = {path: checksum for path, checksum in expected.items() if path.endswith(".png")}
    require(2 <= len(files) <= 16, "unexpected-fixture-png-count")
    script = f"""import base64, json
from pathlib import Path
paths = {sorted(files)!r}
print(json.dumps({{path: base64.b64encode((Path('/var/lib/tachyron') / path).read_bytes()).decode() for path in paths}}))
"""
    encoded = json.loads(docker(*args, "exec", "-T", "backend", "python", "-", env=env, source=script))
    require(encoded.keys() == files.keys(), "fixture-png-roster-mismatch")
    report["sealed_pngs"] = {}
    for index, path in enumerate(sorted(files)):
        payload = base64.b64decode(encoded[path], validate=True)
        require(len(payload) <= 4096 and sha(payload) == files[path], "fixture-png-hash-mismatch")
        name = f"fixture-{index:02d}.png"
        (EVIDENCE / name).write_bytes(payload)
        report["sealed_pngs"][name] = {"relative_path": path, "sha256": files[path]}


def phase_setup():
    report["engine_id"] = docker("info", "--format", "{{.ID}}")
    report["boot_id"] = str(UUID(Path("/proc/sys/kernel/random/boot_id").read_text().strip()))
    require(bool(report["engine_id"]), "engine-id-missing")
    root = docker("info", "--format", "{{.DockerRootDir}}")
    report["storage"] = command("sudo", "-n", "findmnt", "--target", root, "--noheadings", "--output", "FSTYPE").strip()
    require(report["storage"] == "ext4", "engine-storage-is-not-ext4")
    report["root"] = PRODUCT.name
    smoke.require = require
    smoke.request = api_request


def audit_cleanup(projects):
    for project in reversed(projects):
        clean_project(project, model(project))
    report["after"] = inventory_summary(engine_inventory())
    require(report["after"] == report["before"], "unrelated-engine-inventory-changed")


def source_campaign(transfer):
    project = f"tachyron-116-{run_id}-source"
    control = f"tachyron-116-{run_id}-local-control"
    bundle = transfer / "archive"
    transfer.mkdir(mode=0o700, exist_ok=True)
    with stage("source-stock-workload"):
        selected = model(project)
    try:
        with stage("source-stock-workload-and-stop"):
            launch("start", project)
            original = baseline(project)
            retain_synthetic_pngs(project, original[-1])
            running = ownership_snapshot(project, selected, "running")
            launch("stop", project)
            stopped = ownership_snapshot(project, selected, "exited")
            require(dict(running, backend_exit_code=stopped["backend_exit_code"]) == stopped,
                    "source-resource-identity-changed-after-stop")
        with stage("portable-backup-and-trusted-image-transfer"):
            result = backup("backup", bundle, "--project", project, "--portable")
            match = re.search(r"(?m)^PASS backup-manifest-sha256: ([a-f0-9]{64})$", result)
            require(match is not None, "trusted-manifest-digest-missing")
            trusted = match[1]
            fixed = archive_snapshot(bundle)
            require(fixed["manifest.json"] == trusted, "source-manifest-digest-mismatch")
            manifest = json.loads((bundle / "manifest.json").read_bytes())
            require(manifest["version"] == 2, "source-is-not-portable")
            backup("verify", bundle, "--manifest-sha256", trusted)
            tags = [f"{project}-{role}:latest" for role in ("backend", "dashboard")]
            for role, tag in zip(("backend", "dashboard"), tags, strict=True):
                require(docker("image", "inspect", "--format", "{{.Id}}", tag) == manifest[role],
                        "source-tag-image-mismatch")
            images = transfer / "images.tar.gz"
            docker("image", "save", "--output", transfer / "images.tar", *tags, timeout=240)
            command("gzip", "-1", transfer / "images.tar", timeout=240)
            require(images.stat().st_size < 450 * 2**20, "transfer-artifact-size-limit")
            report["image_archive_sha256"] = file_hash(images)
            report["image_ids"] = {role: manifest[role] for role in ("backend", "dashboard")}
            report["source_stopped"] = stopped
        with stage("ordinary-same-engine-control"):
            backup("restore", bundle, "--project", control, "--manifest-sha256", trusted)
            require("Owned project process state is stopped." in launch("status", control),
                    "ordinary-same-engine-restore-failed")
            report["ordinary_same_engine_control"] = ownership_snapshot(control, model(control), "created")
        with stage("source-content-and-archive-preservation"):
            recapture = transfer.parent / f"portable-recapture-{run_id}"
            backup("backup", recapture, "--project", project)
            captured = archive_snapshot(recapture)
            require(captured["state.bin"] == fixed["state.bin"], "source-volume-bytes-changed")
            require(ownership_snapshot(project, selected, "exited") == stopped,
                    "source-resource-identity-changed")
            require(archive_snapshot(bundle) == fixed, "source-archive-changed")
            report["source_integrity"] = {"archive": fixed, "recapture_sha256": captured["state.bin"]}
        (transfer / "fixture.json").write_text(json.dumps({
            "engine_id": report["engine_id"], "boot_id": report["boot_id"],
            "root": report["root"], "compose": report["compose_sha256"], "source_inventory": report["before"],
            "original": original, "archive": fixed, "image_sha256": report["image_archive_sha256"],
            "source_stopped": stopped,
        }))
        with (Path(os.environ["GITHUB_OUTPUT"])).open("a", encoding="ascii") as stream:
            stream.write(f"trusted={trusted}\nfixture={file_hash(transfer / 'fixture.json')}\n")
    finally:
        with stage("scoped-source-disposal"):
            audit_cleanup([project, control])


def file_hash(path):
    with path.open("rb") as stream:
        from hashlib import file_digest
        return file_digest(stream, "sha256").hexdigest()


def receipt_file(project):
    return Path.home() / ".tachyron-deployments" / f"{project}.json"


def refusal_and_capture(name, bundle, project, trusted, code, *, portable=True, env_file=None):
    before = engine_inventory()
    tags = image_inventory()
    receipt = receipt_file(project)
    original = receipt.read_bytes() if receipt.exists() else None
    args = ["--project", project, "--manifest-sha256", trusted]
    if portable:
        args.append("--portable")
    if env_file is not None:
        args.extend(("--env-file", env_file))
    response = backup("restore", bundle, *args, expected=1)
    require(f"BLOCKER {code}:" in response, f"{name}-unexpected-refusal")
    require(engine_inventory() == before and image_inventory() == tags
            and (receipt.read_bytes() if receipt.exists() else None) == original,
            f"{name}-mutated-destination")
    report.setdefault("refusals", {})[name] = {"code": code, "unchanged": True, "receipt_present": original is not None}


def interrupt(bundle, project, trusted):
    marker = bundle.parent / "before-transfer"
    payload = """
import os
import sys
import time
from pathlib import Path
from scripts import compose_backup

def pause(*args):
    Path(os.environ["PORTABLE_READY"]).touch(exist_ok=False)
    time.sleep(120)

compose_backup.transfer = pause
raise SystemExit(compose_backup.main(sys.argv[1:]))
"""
    argv = [sys.executable, "-c", payload, "restore", "--portable", "--archive", str(bundle),
            "--project", project, "--manifest-sha256", trusted]
    with subprocess.Popen(argv, cwd=PRODUCT, stdin=subprocess.DEVNULL,
                          stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                          env={**os.environ, "PORTABLE_READY": str(marker)}) as child:
        try:
            bound = time.monotonic() + 60
            while not marker.exists() and child.poll() is None and time.monotonic() < bound:
                time.sleep(0.2)
            require(marker.exists() and child.poll() is None, "interrupt-checkpoint-not-reached")
            lock = receipt_file(project).parent / "operation.lock"
            initial_lock = lock.lstat()
            pending = receipt_file(project).read_bytes()
            received = json.loads(pending)
            require(received["resources"] is None and re.fullmatch("[a-f0-9]{64}", received["selection"]),
                    "interrupt-checkpoint-not-pending")
            resources = scoped_resources(project)
            require({kind: len(items) for kind, items in resources.items()}
                    == {"container": 2, "volume": 1, "network": 2}, "interrupt-resource-count")
            require(set(docker("container", "inspect", "--format", "{{.State.Status}}",
                               *resources["container"]).splitlines()) == {"created"},
                    "interrupt-containers-started")
            child.kill()
            require(child.wait(timeout=10) == -9, "interruption-signal-not-observed")
            require("pending ownership receipt" in launch("status", project), "pending-not-reported")
            require("BLOCKER startup-lock:" in launch("resume", project, expected=1),
                    "abandoned-lock-did-not-fence-mutations")
            require(os.path.samestat(initial_lock, lock.lstat()) and not any(lock.iterdir()),
                    "unexpected-operation-lock-change")
            # This is the exact empty lock created by the killed child on an exclusive runner.
            lock.rmdir()
            for action in ("start", "resume", "stop", "restart"):
                response = launch(action, project, expected=1)
                expected = ("deployment-owner", "project-existing", "project-ownership") if action == "start" else ("deployment-owner",)
                require(any(f"BLOCKER {code}:" in response for code in expected), f"pending-{action}-refusal")
            refusal_and_capture("pending", bundle, project, trusted, "restore-destination")
            require(receipt_file(project).read_bytes() == pending and scoped_resources(project) == resources,
                    "pending-deployment-identity-changed")
            report["interruption"] = {
                "checkpoint": "after stock create and before transfer",
                "exit": -9,
                "pending_receipt": received,
                "pending_receipt_sha256": sha(pending),
                "resources": resources,
                "lock_refused_resume": True,
                "pending_refused": ["start", "resume", "stop", "restart", "restore"],
            }
        finally:
            if child.poll() is None:
                child.kill()
                child.wait(timeout=10)


def destination_campaign(transfer):
    with stage("qualify-distinct-destination-and-verify-transfer"):
        bundle = transfer / "archive"
        os.chmod(bundle, 0o700)
        for item in bundle.iterdir():
            os.chmod(item, 0o600)
        metadata = transfer / "fixture.json"
        require(file_hash(metadata) == os.environ["TRUSTED_FIXTURE"], "fixture-trust-mismatch")
        fixture = json.loads(metadata.read_bytes())
        trusted = os.environ["TRUSTED_MANIFEST"]
        require(fixture["boot_id"] != report["boot_id"], "source-and-destination-share-a-kernel-boot")
        require(fixture["source_inventory"]["network"] != report["before"]["network"], "source-and-destination-network-identities-match")
        report["source_boot_id"] = fixture["boot_id"]
        report["source_network_inventory"] = fixture["source_inventory"]["network"]
        require(fixture["root"] != report["root"], "source-and-destination-checkout-names-are-identical")
        require(fixture["compose"] == report["compose_sha256"], "product-compose-mismatch")
        report["source_engine_id"] = fixture["engine_id"]
        report["source_checkout_name"] = fixture["root"]
        fixed = archive_snapshot(bundle)
        require(fixed == fixture["archive"] and fixed["manifest.json"] == trusted, "transferred-archive-mismatch")
        images = transfer / "images.tar.gz"
        require(file_hash(images) == fixture["image_sha256"], "transferred-image-archive-mismatch")
        report["image_archive_sha256"] = fixture["image_sha256"]
        report["archive_sha256"] = fixed
    fresh, partial = (f"tachyron-116-{run_id}-{suffix}" for suffix in ("restored", "partial"))
    try:
        with stage("verify-portable-archive-and-refuse-incompatible-destinations"):
            backup("verify", bundle, "--manifest-sha256", trusted)
            other_digest = ("0" if trusted[0] != "0" else "1") + trusted[1:]
            refusal_and_capture("wrong-digest", bundle, fresh, other_digest, "backup-trust")
            corrupt = transfer / "tampered-archive"
            shutil.copytree(bundle, corrupt)
            with (corrupt / "state.bin").open("r+b") as stream:
                stream.seek(-1, os.SEEK_END)
                last = stream.read(1)
                stream.seek(-1, os.SEEK_END)
                stream.write(bytes([last[0] ^ 1]))
            refusal_and_capture("corrupt-payload", corrupt, fresh, trusted, "backup")
            refusal_and_capture("ordinary-cross-engine", bundle, fresh, trusted, "backup-compatibility", portable=False)
            refusal_and_capture("missing-exact-images", bundle, fresh, trusted, "backup-images")
            wrong_env = transfer / "different.env"
            wrong_env.write_text("TACHYRON_COMPOSE_CPUS=3\n")
            refusal_and_capture("changed-compose-inputs", bundle, fresh, trusted, "backup-compatibility", env_file=wrong_env)
            docker("image", "load", "--input", images, timeout=240)
            manifest = json.loads((bundle / "manifest.json").read_bytes())
            report["image_ids"] = {role: manifest[role] for role in ("backend", "dashboard")}
            for identifier in report["image_ids"].values():
                require(docker("image", "inspect", "--format", "{{.Id}} {{.Os}}/{{.Architecture}}", identifier)
                        == identifier + " linux/amd64", "loaded-image-mismatch")
            occupied = f"{fresh}_state"
            require(docker("volume", "create", "--label", f"{CAMPAIGN_LABEL}={run_id}", occupied)
                    == occupied, "occupied-volume-create")
            try:
                refusal_and_capture("foreign-volume", bundle, fresh, trusted, "restore-destination")
            finally:
                body = json.loads(docker("volume", "inspect", occupied))[0]
                require(body["Labels"].get(CAMPAIGN_LABEL) == run_id, "occupied-volume-owner-changed")
                docker("volume", "rm", occupied)
        with stage("interrupt-partial-destination-and-verify-fencing"):
            interrupt(bundle, partial, trusted)
        with stage("fresh-portable-restore-and-explicit-resume"):
            backup("restore", bundle, "--project", fresh, "--manifest-sha256", trusted, "--portable")
            require("Owned project process state is stopped." in launch("status", fresh), "restored-receipt-not-stopped")
            created = ownership_snapshot(fresh, model(fresh), "created")
            require(set(created["containers"]).isdisjoint(fixture["source_stopped"]["containers"]),
                    "destination-container-identity-not-new")
            require(created["receipt_sha256"] != fixture["source_stopped"]["receipt_sha256"], "receipt-reused")
            report["restored_stopped"] = created
            launch("resume", fresh)
            require(ownership_snapshot(fresh, model(fresh), "running") == created, "resume-changed-resource-identities")
            report["restored_parity"] = read_recovered(fresh, fixture["original"])
            retain_synthetic_pngs(fresh, fixture["original"][-1])
            launch("stop", fresh)
            require(archive_snapshot(bundle) == fixed, "destination-archive-changed")
    finally:
        with stage("scoped-destination-disposal"):
            audit_cleanup([fresh, partial])


def main():
    EVIDENCE.mkdir(parents=True, exist_ok=True)
    transfer = Path(os.environ["RUNNER_TEMP"]) / "portable-transfer"
    phase = os.environ["PORTABLE_PHASE"]
    try:
        with stage("qualify-native-stock-engine"):
            bootstrap()
            phase_setup()
        if phase == "source":
            source_campaign(transfer)
        else:
            destination_campaign(transfer)
    except BaseException:
        report["acceptance"]["standalone"]["outcome"] = "failed"
        save()
        return 1
    report["acceptance"]["standalone"]["outcome"] = "passed"
    save()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

