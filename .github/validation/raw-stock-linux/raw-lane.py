"""Exercise the stock raw Compose contracts on one disposable Linux runner."""
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import subprocess
import sys
from threading import Event, Thread
from time import monotonic, sleep
from uuid import UUID, uuid4

from PIL import Image

from scripts import compose_preflight as preflight
from scripts import deployment_config as config
from scripts.deployment_ownership import expected_names
from tachyron.processing.processor import output_filename

from runner import Blocked, image_inventory, list_inventory, require

LABEL = "com.docker.compose.project"
LANES = {"raw-batch": ("batch", False), "raw-batch-fourth": ("batch", True), "raw-stream": ("stream", False)}
REPORT = {"steps": []}
PROBE = Path(__file__).with_name("container-probe.py").read_text(encoding="utf-8")
PYTHON = "/app/.venv/bin/python"


def execute(*args, stage, env=None, timeout=45, source=None, accepted=(0,)):
    try:
        result = subprocess.run(args, input=source, capture_output=True, text=True, env=env, timeout=timeout,
                                check=False)
    except (OSError, subprocess.TimeoutExpired) as exc:
        REPORT["steps"].append({"stage": stage, "status": type(exc).__name__})
        raise Blocked(stage) from None
    tags = re.findall(r"(?m)^(?:PASS|WARNING|UNKNOWN|BLOCKER) [a-z-]+(?=:)", result.stdout)
    observation = {"stage": stage, "exit": result.returncode, "diagnostics": tags}
    if stage == "raw-compose-model" and result.returncode:
        observation["missing_variables"] = sorted(set(
            re.findall(r"required variable (TACHYRON_[A-Z0-9_]+)", result.stderr)
        ))
        observation["compose_diagnostics"] = sorted(
            key for key in ("interpolating", "undefined volume", "undefined network", "invalid project",
                            "env file", "unknown flag", "invalid type")
            if key in result.stderr.lower()
        )
    if stage == "real-legacy-worker-and-runtime-refusal" and result.returncode:
        category = re.search(r"(?m)^Scoped probe failed: ([A-Za-z_]+)$", result.stderr)
        if category:
            observation["runtime_error_class"] = category[1]
    REPORT["steps"].append(observation)
    require(result.returncode in accepted, stage)
    return result.stdout.strip()


def docker(*args, stage="docker-observation", **options):
    return execute("docker", "--context", "default", *args, stage=stage, **options)


def json_lines(output):
    return [json.loads(line) for line in output.splitlines() if line.startswith("{")]


def chmod_acl(path, rights, recursive=False):
    options = ("-R",) if recursive else ()
    execute("setfacl", *options, "-m", f"u:10001:{rights}", str(path), stage="native-fixture-acl")


def prepare_fixture(root, mode):
    private, dataset = root / "private", root / "dataset"
    private.mkdir(mode=0o700)
    dataset.mkdir(mode=0o700)
    with Image.new("RGB", (4000, 4000), (231, 29, 47)) as image:
        for index in range(16):
            left = index * 250
            color = (index * 17, (255 - index * 11) % 256, index * 13)
            image.paste(color, (left, 300 * (index % 9), left + 250, 4000))
        image.save(dataset / "red.png")
    require((dataset / "red.png").stat().st_size <= 2**20, "large-input-compressed-limit")
    if mode == "batch":
        with Image.new("RGB", (97, 63), "blue") as image:
            image.paste((71, 91, 199), (7, 4, 83, 44))
            image.save(dataset / "blue.jpg")
    config.prepare_tls(private / "tls", mode)
    chmod_acl(private / "tls", "rX", recursive=True)
    chmod_acl(dataset, "rX", recursive=True)
    workload = uuid4().hex
    if mode == "batch":
        values = {"TACHYRON_BATCH_ID": str(UUID(workload)),
                  "TACHYRON_BATCH_INPUT": str(dataset), "TACHYRON_BATCH_TLS": str(private / "tls")}
    else:
        values, _ = config.prepare_stream(private, (dataset / "red.png").read_bytes())
        config.write_private(private / "producer/input.png", (dataset / "red.png").read_bytes())
        for name in ("consumer.password", "operator.password", "producer"):
            chmod_acl(private / name, "rX", recursive=True)
    env_file = private / "compose.env"
    config.write_private(env_file, config.dotenv(values))
    return env_file, dataset, workload


def resources(project):
    filt = ("--filter", f"label={LABEL}={project}")
    return {
        "container": sorted(docker("container", "ls", "-aq", "--no-trunc", *filt).splitlines()),
        "volume": sorted(docker("volume", "ls", "-q", *filt).splitlines()),
        "network": sorted(docker("network", "ls", "-q", "--no-trunc", *filt).splitlines()),
    }


def container(run, name):
    identity = run("ps", "--all", "--no-trunc", "-q", name)
    require(re.fullmatch("[a-f0-9]{64}", identity), "missing-service-container")
    return identity


def view(identity, field):
    return json.loads(docker("container", "inspect", "--format", "{{json " + field + "}}", identity))


def observe_boundaries(run, project, model, roster):
    report = []
    addresses = {}
    identities = set()
    for name in roster:
        ident = container(run, name)
        identities.add(ident)
        host = view(ident, ".HostConfig")
        require(not host["PortBindings"] and host["NetworkMode"] != "host", "unexpected-host-ingress")
        actual_networks = view(ident, ".NetworkSettings.Networks")
        expected = model["services"][name]
        require(set(actual_networks) == {f"{project}_{key}" for key in expected["networks"]},
                "service-network-membership-mismatch")
        addresses[name] = {key: row["IPAddress"] for key, row in actual_networks.items()}
        mounts = {row["Destination"]: row for row in view(ident, ".Mounts")}
        bind_targets = []
        for mounted in expected.get("volumes", []):
            if mounted["type"] != "bind":
                continue
            actual = mounts[mounted["target"]]
            require(mounted["read_only"] and not actual["RW"] and actual["Type"] == "bind"
                    and Path(actual["Source"]).resolve() == Path(mounted["source"]).resolve(),
                    "actual-private-mount-mismatch")
            bind_targets.append(mounted["target"])
        if name in {"worker1", "worker2", "consumer", "coordinator", "stream-init"}:
            require(view(ident, ".Config.User") == "10001:10001", "unexpected-service-uid")
        report.append({"service": name, "container": ident, "networks": sorted(actual_networks),
                       "readonly_binds": sorted(bind_targets), "published_ports": []})
    networks = []
    for ident in resources(project)["network"]:
        row, = json.loads(docker("network", "inspect", ident))
        require(row["Internal"] and row["Driver"] == "bridge" and set(row["Containers"] or {}) <= identities,
                "unexpected-private-network-or-peer")
        networks.append({"name": row["Name"], "internal": True})
    require(set(row["name"] for row in networks) == expected_names(model, "networks"), "missing-project-network")
    REPORT["private_boundaries"] = {"services": report, "networks": networks}
    return addresses


def scoped_cleanup(run, project, plan, model, overlay):
    state = resources(project)
    ids = set(state["container"])
    require(set(state["volume"]) <= expected_names(model, "volumes"), "foreign-volume-name")
    for ident in ids:
        labels = view(ident, ".Config.Labels")
        require(labels[LABEL] == project and labels["com.docker.compose.service"] in model["services"]
                and Path(labels["com.docker.compose.project.working_dir"]).resolve() == Path.cwd().resolve()
                and labels["com.docker.compose.project.config_files"].split(",") == [*map(str, plan.files), str(Path(overlay).resolve())],
                "foreign-container-scope")
    for ident in state["network"]:
        row, = json.loads(docker("network", "inspect", ident))
        require(row["Name"] in expected_names(model, "networks") and row["Labels"].get(LABEL) == project
                and set(row["Containers"] or {}) <= ids, "foreign-network-scope")
    for name in state["volume"]:
        attached = set(docker("container", "ls", "-aq", "--no-trunc", "--filter", f"volume={name}").splitlines())
        require(attached <= ids, "foreign-volume-attachment")
    if any(state.values()):
        run("down", "--volumes", "--timeout", "20", stage="dispose-owned-project", timeout=150)
    require(not any(resources(project).values()), "fixture-resources-remain")


def python_tool(run, service, *args, stage, source=PROBE, flags=()):
    return run("run", "--rm", "--no-deps", "-T", "--entrypoint", PYTHON, *flags, service, "-", *args,
               stage=stage, source=source, timeout=45)


def network_probe(run, target, peers):
    probe = json.loads(python_tool(run, "worker1", "worker", target, *peers, stage="worker-mtls-network-probe"))
    require(probe["wrong_worker_name"] == "pin-mismatch-refused"
            and probe["absent_client_certificate"] == "refused"
            and probe["private_peer_routes_refused"] == len(peers), "worker-boundary-proof")
    python_tool(run, "worker1", stage="unrelated-uid-denied", flags=("--user", "10002:10002"),
                source="from pathlib import Path\ntry:\n Path('/tls/key.pem').read_bytes()\n"
                       "except PermissionError:\n raise SystemExit(0)\nraise SystemExit(1)\n")
    REPORT["worker_authentication"] = probe
    REPORT["unrelated_uid_tls_key"] = "permission-denied"
    old = subprocess.check_output(
        ["git", "show", "5e807a09f77230231613223ea346a91f8dca859a:apps/server/tachyron/remote/worker.py"], text=True)
    REPORT["runtime_refusal"] = json.loads(python_tool(
        run, "worker1", "runtime", target, stage="real-legacy-worker-and-runtime-refusal",
        source=PROBE.replace("LEGACY_WORKER_SOURCE", repr(old))))
    require(REPORT["runtime_refusal"] == {
        "legacy_worker": "FAILED_PRECONDITION",
        "wrong_pipeline": "FAILED_PRECONDITION",
        "wrong_pillow": "FAILED_PRECONDITION",
    }, "runtime-refusal-statuses")
    REPORT["runtime_refusal"]["legacy_worker_sha256"] = sha256(old.encode()).hexdigest()


def protected_png(path, evidence, ordinal, original, digest, size=None):
    raw = path.read_bytes()
    actual = sha256(raw).hexdigest()
    require(actual == digest and (size is None or len(raw) == size), "committed-byte-digest-mismatch")
    with Image.open(path) as image, Image.open(original) as source:
        with source.convert("RGB").resize((256, 256), Image.Resampling.LANCZOS) as expected:
            pixels = image.tobytes()
            require(image.format == "PNG" and image.mode == "RGB" and image.size == (256, 256)
                    and pixels == expected.tobytes(), "committed-output-pixels-mismatch")
            require(0 < len(raw) <= 263169, "rgb-output-size-bound")
            pixel_digest = sha256(pixels).hexdigest()
    name = f"raw-task-{ordinal}.png"
    (evidence / name).write_bytes(raw)
    return {"ordinal": ordinal, "file": name, "sha256": actual, "pixel_sha256": pixel_digest,
            "size": len(raw), "mode": "RGB", "dimensions": [256, 256]}


def ring(run, project, roster):
    ips = {name: view(container(run, name), ".NetworkSettings.Networks")[project + "_storage"]["IPAddress"]
           for name in roster}
    deadline = monotonic() + 95
    while monotonic() < deadline:
        report = run("exec", "-T", "db1", "nodetool", "status", stage="read-storage-membership", timeout=40)
        normal = {tokens[1] for line in report.splitlines() if (tokens := line.split()) and tokens[0] == "UN"}
        if set(ips.values()) == normal:
            return {name: "Up/Normal" for name in roster}
        sleep(2)
    raise Blocked("storage-ring-not-up-normal")


def start_workers(run):
    run("up", "--no-start", "--no-deps", "worker1", "worker2", stage="create-configured-workers", timeout=70)
    identities = {name: container(run, name) for name in ("worker1", "worker2")}
    done = Event()
    observed = {}
    failures = []
    def capture():
        try:
            deadline = monotonic() + 85
            while not done.is_set() and monotonic() < deadline:
                for service, identity in identities.items():
                    systemd = Path("/sys/fs/cgroup/system.slice") / f"docker-{identity}.scope"
                    cgroupfs = Path("/sys/fs/cgroup/docker") / identity
                    for group in (systemd, cgroupfs):
                        try:
                            peak = int((group / "memory.peak").read_text())
                            limit = int((group / "memory.max").read_text())
                        except (FileNotFoundError, ProcessLookupError):
                            continue
                        older = observed.get(service, {}).get("peak_bytes", 0)
                        observed[service] = {"peak_bytes": max(older, peak), "limit_bytes": limit}
                done.wait(0.02)
        except Exception as exc:
            failures.append(type(exc).__name__)
    poller = Thread(target=capture, daemon=True)
    poller.start()
    try:
        run("start", "worker1", "worker2", stage="start-configured-workers", timeout=75)
    except BaseException:
        done.set()
        poller.join()
        raise
    return done, poller, observed, failures


def finish_measurement(monitor):
    done, poller, observed, failures = monitor
    done.set()
    poller.join()
    require(not failures and set(observed) == {"worker1", "worker2"}, "missing-worker-cgroup-memory")
    require(all(0 < entry["peak_bytes"] < entry["limit_bytes"] == 512 * 2**20 for entry in observed.values()),
            "worker-memory-bound")
    REPORT["worker_cgroup_memory"] = observed


def batch(run, project, model, dataset, workload, evidence, fourth):
    storage = ["db1", "db2", "db3"]
    run("up", "-d", "--wait", "--wait-timeout", "510", *storage, stage="start-three-storage-nodes", timeout=550)
    REPORT["three_node_checkpoint"] = ring(run, project, storage)
    if fourth:
        run("up", "-d", "--wait", "--wait-timeout", "240", "db4", stage="start-fourth-storage-node", timeout=275)
        storage.append("db4")
    REPORT["storage_ring"] = ring(run, project, storage) if fourth else REPORT["three_node_checkpoint"]
    run("build", "coordinator", "worker1", "worker2", stage="build-raw-stock-images", timeout=480)
    run("up", "-d", "--wait", "--wait-timeout", "185", "coordinator",
        stage="start-finite-coordinator", timeout=210)
    db_ip = view(container(run, "db1"), ".NetworkSettings.Networks")[project + "_storage"]["IPAddress"]
    network_probe(run, "coordinator", [db_ip + ":9042"])
    monitor = start_workers(run)
    try:
        identity = container(run, "coordinator")
        require(docker("wait", identity, stage="coordinator-terminal", timeout=155) == "0",
                "raw-coordinator-exit")
    finally:
        finish_measurement(monitor)
    observe_boundaries(run, project, model, [*storage, "coordinator", "worker1", "worker2"])
    reports = json_lines(run("logs", "--no-log-prefix", "--no-color", "coordinator", stage="read-cli-batch-report"))
    sources = [file.name for file in sorted(dataset.iterdir())]
    require(len(reports) == 1 and set(reports[0]) == set(sources), "unexpected-cli-batch-report")
    rows = json.loads(python_tool(run, "coordinator", "ledger", workload, str(len(sources)),
                                 stage="read-committed-batch-ledger"))
    files = evidence.parent / "copied-results"
    files.mkdir()
    run("cp", "coordinator:/state/results/.", str(files), stage="copy-batch-result-volume")
    require({path.name for path in files.iterdir()} == {output_filename(name) for name in sources},
            "unexpected-result-volume-files")
    results = []
    for index, (name, row) in enumerate(zip(sources, rows, strict=True)):
        require(row["state"] == "succeeded" and row["worker"] in {"worker1", "worker2"}
                and reports[0][name] == [row["state"], row["worker"]], "batch-ledger-report-mismatch")
        results.append(protected_png(files / output_filename(name), evidence, index, dataset / name,
                                     row["digest"], row["size"]))
    REPORT.update(workload=workload, terminal=reports[0], outputs=results)


def stream(run, tools, project, model, dataset, event_id, evidence):
    run("up", "-d", "--build", "consumer", stage="start-raw-consumer-and-dependencies", timeout=690)
    run("build", "worker1", "worker2", stage="build-raw-stock-worker-images", timeout=180)
    tools("build", "producer", "operator", stage="build-raw-stock-tool-images", timeout=180)
    services = ["db1", "db2", "db3", "broker", "stream-init", "consumer", "worker1", "worker2"]
    REPORT["broker_authentication"] = json.loads(python_tool(tools, "producer", "broker",
                                                             stage="broker-auth-and-scope-refusals"))
    operator = ("run", "--rm", "--no-deps", "-T", "operator", "--user=operator", "--password-file=/run/operator-password")
    initial, = json_lines(tools(*operator, "status", stage="operator-initial-status"))
    require(initial["status"] == "broker" and initial["retained"] == initial["ack_floor"] == 0, "nonempty-initial-broker")
    producer = ("run", "--rm", "--no-deps", "-T", "producer", "--user=producer1", "--password-file=/producer/password",
                "publish", "--outbox=/state", f"--event-id={event_id}")
    first, = json_lines(tools(*producer, "--image=/producer/input.png", stage="raw-producer-offer"))
    require(first["status"] == "accepted" and re.fullmatch("[a-f0-9]{32}", first["event"])
            and first["sequence"] == 1 and first["digest"] == sha256((dataset/"red.png").read_bytes()).hexdigest(),
            "unexpected-producer-receipt")
    REPORT["producer_receipts"] = [first]
    # Raw stream opens the mTLS listener only inside an active delivery.
    # Hold stock workers until the negative probes finish on that exact listener.
    run("exec", "-T", "consumer", PYTHON, "-c",
        "import socket,time\nfor _ in range(35):\n"
        " try:\n  socket.create_connection(('127.0.0.1',5443),1).close();break\n"
        " except OSError:\n  time.sleep(1)\nelse:\n raise SystemExit(1)",
        stage="wait-for-active-delivery-listener", timeout=55)
    storage_ip = view(container(run, "db1"), ".NetworkSettings.Networks")[project + "_storage"]["IPAddress"]
    broker_ip = view(container(run, "broker"), ".NetworkSettings.Networks")[project + "_ingress"]["IPAddress"]
    network_probe(run, "consumer", [storage_ip + ":9042", broker_ip + ":4222"])
    monitor = start_workers(run)
    observe_boundaries(run, project, model, services)
    replay, = json_lines(tools(*producer, "--replay", stage="raw-producer-staged-replay"))
    require(replay["status"] == "accepted" and replay["event"] == first["event"]
            and replay["digest"] == first["digest"] and replay["sequence"] == 2, "unexpected-replay-receipt")
    deadline = monotonic() + 120
    while monotonic() < deadline:
        logs = json_lines(run("logs", "--no-log-prefix", "--no-color", "consumer", stage="read-consumer-receipts"))
        done = {entry["sequence"]: entry for entry in logs if entry.get("status") == "acknowledged"}
        if set(done) == {1, 2}:
            break
        sleep(2)
    else:
        raise Blocked("stream-terminal-timeout")
    finish_measurement(monitor)
    require(all(item["event"] == first["event"] and item["outcome"] == "succeeded"
                and item["digest"] == done[1]["digest"] and item["attempt"] == done[1]["attempt"]
                for item in done.values()), "stream-authoritative-replay-mismatch")
    status, = json_lines(tools(*operator, "status", stage="operator-retained-status"))
    require(status["retained"] == status["ack_floor"] == 2 and status["pending"] == status["ack_pending"] == 0,
            "stream-ack-floor-mismatch")
    run("stop", "--timeout", "20", "consumer", stage="pause-consumer-for-operator-inspect")
    events = json_lines(tools(*operator, "inspect", "--state=/state", "--cassandra=db1", "--cassandra=db2",
                                "--cassandra=db3", "--start=1", "--through=2", stage="operator-retained-inspect"))
    require(events == [{"sequence": seq, "event": first["event"], "status": "terminal", "outcome": "succeeded"}
                       for seq in (1, 2)], "unexpected-operator-checkpoint")
    files = evidence.parent / "copied-results"
    files.mkdir()
    run("cp", f"consumer:/state/events/{first['event']}/results/.", str(files), stage="copy-stream-result-volume")
    path, = files.iterdir()
    result = protected_png(path, evidence, 0, dataset/"red.png", done[1]["digest"])
    REPORT.update(producer_receipts=[first, replay], consumer_receipts=list(done.values()), operator_status=status,
                  operator_inspect=events, outputs=[result])


def main():
    evidence = Path(os.environ["EVIDENCE"])
    try:
        qualification = json.loads((evidence/"runner.json").read_bytes())
        require(qualification["status"] == "qualified" and qualification["product_sha"] == os.environ["PRODUCT_SHA"],
                "unqualified-runner-or-product")
        lane = os.environ["LANE"]
        mode, fourth = LANES[lane]
        project = f"tachyron-stock-{os.environ['GITHUB_RUN_ID']}-{lane}"
        require(re.fullmatch(r"tachyron-stock-[0-9]+-raw-[a-z-]+", project), "invalid-fixture-project")
        before = list_inventory(docker)
        images = set(image_inventory(docker))
        require(not any(resources(project).values()), "project-already-exists")
        env_file, dataset, workload = prepare_fixture(evidence.parent, mode)
        plan = preflight.deployment_selection(mode, project, False, False, fourth, env_file)
        settings = preflight.compose_env(plan)
        active, env = preflight.compose_command(plan, settings)
        full, tool_env = preflight.compose_command(plan, settings, stream_tools=mode == "stream")
        overlay = f"compose.rgb.{mode}.yaml"
        def run(*args, **options):
            return docker(*active, "-f", overlay, *args, env=env, **options)
        def tools(*args, **options):
            return docker(*full, "-f", overlay, *args, env=tool_env, **options)
        model = json.loads(tools("config", "--format", "json", "--no-path-resolution", stage="raw-compose-model"))
        require(model["name"] == project, "unexpected-compose-project")
        REPORT.update(product_sha=qualification["product_sha"], harness_sha=qualification["harness_sha"],
                      project=project, lane=lane, profiles=list(plan.profiles), tools_profile=mode == "stream",
                      compose_sha256={path.name: qualification["compose_sha256"][path.name] for path in plan.files},
                      input_sha256={item.name: sha256(item.read_bytes()).hexdigest() for item in sorted(dataset.iterdir())},
                      unrelated_baseline=before, pipeline="resize-rgb-v1",
                      overlay_sha256=qualification["compose_sha256"][overlay])
        try:
            flags = ("--storage-fourth",) if fourth else ()
            execute(sys.executable, "-m", "scripts.compose_preflight", "--mode", mode, "--project", project,
                    "--env-file", str(env_file), *flags, stage="raw-stock-preflight", timeout=50)
            if mode == "batch":
                batch(run, project, model, dataset, workload, evidence, fourth)
            else:
                stream(run, tools, project, model, dataset, workload, evidence)
            REPORT["before_final_stop"] = resources(project)
            run("stop", "--timeout", "20", stage="scoped-stop", timeout=90)
            REPORT["after_final_stop"] = resources(project)
            require(REPORT["before_final_stop"] == REPORT["after_final_stop"], "stop-changed-resource-identity")
        finally:
            scoped_cleanup(tools, project, plan, model, overlay)
            REPORT["project_after_cleanup"] = resources(project)
            REPORT["unrelated_after"] = list_inventory(docker)
            require(REPORT["unrelated_after"] == before, "unrelated-inventory-changed")
            current_images = set(image_inventory(docker))
            REPORT["named_image_additions"] = sorted(current_images-images)
            require(images <= current_images, "existing-images-changed")
        REPORT["status"] = "passed"
        print(f"Raw stock lane {lane} passed.")
    except preflight.PreflightError as exc:
        REPORT["status"] = "failed"
        check_code = exc.args[0] if exc.args else None
        REPORT["diagnostic"] = check_code if isinstance(check_code, str) and re.fullmatch(
            "[a-z-]+", check_code
        ) else "preflight-refusal"
        print(f"Raw stock lane failed: {REPORT['diagnostic']}")
        return 1
    except Exception as exc:
        REPORT["status"] = "failed"
        REPORT["diagnostic"] = str(exc) if isinstance(exc, Blocked) else type(exc).__name__
        print(f"Raw stock lane failed: {REPORT['diagnostic']}")
        return 1
    finally:
        (evidence/"lane.json").write_text(json.dumps(REPORT, indent=2)+"\n", encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
