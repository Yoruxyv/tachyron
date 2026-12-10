"""Matched stock Cassandra durable batches with two host CPU quotas."""
import importlib.util
import ipaddress
import json
import os
from pathlib import Path
import platform
import re
import socket
from statistics import median
import subprocess
import sys
import time
import traceback
from contextlib import ExitStack
from hashlib import sha256
from uuid import uuid4

from PIL import Image
from tachyron.processing import build_manifest
from tachyron.processing.processor import output_filename
from tachyron.remote.ledger import connect
from tachyron.remote.storage import own_volume

helper_path = Path(__file__).with_name("native.py")
spec = importlib.util.spec_from_file_location("native", helper_path)
kit = importlib.util.module_from_spec(spec)
spec.loader.exec_module(kit)
sys.path.insert(0, os.environ["RAW_KIT"])
raw_spec = importlib.util.spec_from_file_location("stock", Path(os.environ["RAW_KIT"]) / "raw-lane.py")
raw = importlib.util.module_from_spec(raw_spec)
raw_spec.loader.exec_module(raw)
E = Path(os.environ["EVIDENCE"])
ROOT = E.parent
PROJECT = f"tachyron-stock-{os.environ['GITHUB_RUN_ID']}-capacity"
PRODUCT = os.environ["PRODUCT_SHA"]
LANE = os.environ["LANE"]
NAMES = ("db1", "db2", "db3")
MEASURE = {"fast": (("fast",), True), "mixed": (("fast", "slow"), True),
           "fixed-mixed": (("fast", "slow"), False)}
R = {"product": PRODUCT, "harness": os.environ["GITHUB_SHA"], "lane": LANE,
     "cases": [], "storage": {}, "steps": raw.REPORT["steps"]}


def require(ok, code):
    if not ok:
        raise RuntimeError(code)


def inputs():
    source = ROOT / "cohorts"
    source.mkdir()
    all_entries = {}
    for name, count, offset in (("calibration", 36, 2), ("evaluation", 12, 53)):
        generated, expected = kit.build_dataset(f"generated-{name}", count, offset)
        for original, record in expected.items():
            folder = source / name / record["class"]
            folder.mkdir(parents=True, exist_ok=True)
            (generated.root / original).rename(folder / original)
            all_entries[f"{name}/{record['class']}/{original}"] = {
                **record, **kit.REPORT["inputs"][f"generated-{name}"]["sizes"][original],
            }
    require(len({r["sha256"] for r in all_entries.values()}) == len(all_entries), "content-cohort-overlap")
    manifest = build_manifest(source)
    R["workload"] = {"manifest": manifest.sha256, "entries": all_entries,
                     "bytes": manifest.total_bytes, "transform": [kit.TRANSFORM.pipeline, 256, 256]}
    return manifest, all_entries


def storage(run):
    run("up", "-d", "--wait", "--wait-timeout", "570", "db3", stage="stock-three-node-start", timeout=620)
    require(raw.ring(run, PROJECT, NAMES) == {name: "Up/Normal" for name in NAMES}, "ring-not-ready")
    hosts = []
    for service in NAMES:
        ident = raw.container(run, service)
        binding = raw.view(ident, ".HostConfig")
        links = raw.view(ident, ".NetworkSettings.Networks")
        require(not binding["PortBindings"] and set(links) == {PROJECT+"_storage"}, "unexpected-storage-publication")
        ip = links[PROJECT+"_storage"]["IPAddress"]
        require(ipaddress.ip_address(ip).is_private, "nonprivate-contact")
        hosts.append(ip)
    R["storage"] = {"members": list(NAMES), "all_up_normal": True, "published_ports": False}
    return hosts


def check_result(area, ledger, batch, manifest, expected):
    terminal = []
    with own_volume(area) as volume:
        for ordinal, entry in enumerate(manifest.entries):
            row = ledger.read_task(batch, ordinal)
            require(row.state == "succeeded" and row.worker in kit.ROSTER and row.attempt == 1,
                    "durable-task-not-first-terminal")
            path = volume.results / output_filename(entry.relative_path)
            result = path.read_bytes()
            require(sha256(result).hexdigest() == row.digest and len(result) == row.size, "result-digest")
            with Image.open(path) as image:
                require((image.format, image.mode, image.size) == ("PNG", "L", (256, 256)), "result-encoding")
                pixels = sha256(image.tobytes()).hexdigest()
            require(expected[entry.relative_path]["pixels"] == pixels, "independent-decoded-pixel-mismatch")
            terminal.append({"key": entry.relative_path, "worker": row.worker,
                             "bytes": row.size, "sha256": row.digest, "pixels": pixels})
    return terminal


def reserve_port():
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        return listener.getsockname()[1]


def ready(proc, port):
    bound = time.monotonic() + 22
    while time.monotonic() < bound:
        require(proc.poll() is None, "coordinator-exited-before-listener")
        try:
            with socket.create_connection(("127.0.0.1", port), timeout=.15):
                return
        except OSError:
            time.sleep(.08)
    raise RuntimeError("coordinator-listener-timeout")


def run_trial(label, manifest, entries, hosts, ledger, ident, roster, enabled, *, live=None):
    private, _, keys, _ = ident
    area = ROOT / label
    area.mkdir()
    state = area / "state"
    state.mkdir()
    allow = area / "allow.json"
    allow.write_text(json.dumps({name: kit.wire.fingerprint(keys[name].pem()) for name in roster}))
    batch = uuid4()
    port = reserve_port()
    active = roster if live is None else live
    cql = [f"--cassandra={host}" for host in hosts]
    command = [sys.executable, "-m", "tachyron.remote", "distributed-coordinator",
               f"--state={state}", f"--batch-id={batch}", f"--input={manifest.root}",
               f"--allow={allow}", f"--listen=127.0.0.1:{port}", "--timeout=95",
               f"--ca={private / 'ca'}", f"--cert={private / 'server.pem'}",
               f"--key={private / 'server.key'}", *cql]
    if enabled:
        command.append("--capacity-calibration")
    with ExitStack() as stack:
        cgroups = {name: stack.enter_context(kit.group(label, name, kit.CPU[name])) for name in active}
        handles = []
        coordinator_group = stack.enter_context(kit.group(label, "coordinator", 100000))
        wrapper = [sys.executable, str(Path(__file__).with_name("worker.py")),
                   str(coordinator_group), str(kit.HOST_CPUS[0])]
        start = time.perf_counter()
        proc = subprocess.Popen([*wrapper, *command[3:]], stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                text=True, start_new_session=True)
        try:
            ready(proc, port)
            worker_epoch = time.perf_counter()
            for name in active:
                scratch = area / name
                scratch.mkdir()
                core = kit.HOST_CPUS[1 + kit.ROSTER.index(name)]
                handles.append(kit.launch(cgroups[name], core, f"--target=localhost:{port}", f"--id={name}",
                                          f"--scratch={scratch}", f"--ca={private / 'ca'}",
                                          f"--cert={private / (name + '.pem')}", f"--key={private / (name + '.key')}"))
            out, err = proc.communicate(timeout=110)
            end = time.perf_counter()
        finally:
            if proc.poll() is None:
                import signal
                os.killpg(proc.pid, signal.SIGTERM)
                try:
                    proc.wait(timeout=4)
                except subprocess.TimeoutExpired:
                    os.killpg(proc.pid, signal.SIGKILL)
                    proc.wait(timeout=4)
            kit.stop(handles, (*cgroups.values(), coordinator_group))
        stats = {name: kit.read_cgroup(path) for name, path in cgroups.items()}
        coordinator_stats = kit.read_cgroup(coordinator_group)
    require(proc.returncode == 0, "durable-coordinator-unsuccessful")
    result = json.loads(out)
    require(len(result) == len(entries) and all(row[0] == "succeeded" and row[1] in active
                                                for row in result.values()), "incomplete-cli-receipt")
    reports = [json.loads(line) for line in err.splitlines() if line.startswith('{"')]
    report = reports[0] if reports else None
    require(len(reports) == int(enabled), "advisory-channel")
    if report:
        require(report["type"] == "capacity_calibration" and report["manifest_sha256"] == manifest.sha256, "advisory-scope")
    terminal = check_result(state, ledger, batch.hex, manifest, entries)
    return {"label": label, "roster": list(roster), "active": list(active), "report": report,
            "elapsed_seconds": end-start, "ready_seconds": end-worker_epoch, "terminal": terminal, "resources": stats,
            "coordinator_resources": coordinator_stats}


def perform(hosts):
    manifest, expected = inputs()
    ident = kit.peers()
    with connect(hosts) as ledger:
        if LANE == "fallback":
            row = run_trial("absent", manifest, expected, hosts, ledger, ident, ("fast","slow"), True, live=("fast",))
            require(row["report"]["reason"] == "worker_unavailable" and "predicted_seconds" not in row["report"], "absence-did-not-fallback")
            R["cases"].append(row)
            return
        # Both measured and fixed arms use the same input and physical stock cluster.
        for rep in range(6):
            order = list(MEASURE)
            order = order[rep % len(order):] + order[:rep % len(order)]
            for arm in order:
                configured, enabled = MEASURE[arm]
                row = run_trial(f"{arm}-{rep}", manifest, expected, hosts, ledger, ident, configured, enabled)
                row.update({"arm": arm, "warmup": rep == 0})
                R["cases"].append(row)
                if enabled:
                    require(row["report"]["status"] == "measured" and row["report"]["evaluation_completed"] == 12,
                            "calibration-inconclusive-" + arm + "-" + str(row["report"].get("reason")))
        out = {}
        for arm in MEASURE:
            rows = [row for row in R["cases"] if row["arm"] == arm and not row["warmup"]]
            out[arm] = {"elapsed_median_seconds": median(row["elapsed_seconds"] for row in rows),
                        "ready_median_seconds": median(row["ready_seconds"] for row in rows),
                        "median_worker_cpu_seconds": median(sum(item["cpu_usec"] for item in row["resources"].values())/1e6 for row in rows),
                        "max_worker_peak_bytes": max(max(item["memory_peak_bytes"] for item in row["resources"].values()) for row in rows),
                        "median_coordinator_cpu_seconds": median(row["coordinator_resources"]["cpu_usec"]/1e6 for row in rows),
                        "max_coordinator_peak_bytes": max(row["coordinator_resources"]["memory_peak_bytes"] for row in rows)}
            if MEASURE[arm][1]:
                out[arm]["median_predicted_seconds"] = median(row["report"]["predicted_seconds"] for row in rows)
                out[arm]["median_evaluation_seconds"] = median(row["report"]["elapsed_seconds"] for row in rows)
                out[arm]["median_absolute_error_pct"] = median(100*row["report"]["absolute_error_seconds"]/row["report"]["elapsed_seconds"] for row in rows)
        R["summary"] = out


def main():
    require(re.fullmatch(r"tachyron-stock-[0-9]+-capacity", PROJECT), "unowned-project-label")
    require(kit.text(["git", "rev-parse", "HEAD"]) == PRODUCT, "product-pin")
    require(len(kit.HOST_CPUS) >= 4, "insufficient-host-cores")
    os.sched_setaffinity(0, {kit.HOST_CPUS[0]})
    R["host"] = {"architecture": platform.machine(), "runner_image": os.environ.get("ImageVersion"),
                 "cpu_count": len(kit.HOST_CPUS), "memory_per_worker": kit.MEMORY, "cpu_us_per_100ms": kit.CPU,
                 "engine": raw.docker("version","--format","{{.Server.Version}}",stage="engine")}
    before = raw.list_inventory(raw.docker)
    require(not any(raw.resources(PROJECT).values()), "project-already-exists")
    fixture = ROOT / "stock"
    fixture.mkdir()
    env, _, _ = raw.prepare_fixture(fixture, "batch")
    plan = raw.preflight.deployment_selection("batch", PROJECT, False, False, False, env)
    command, context = raw.preflight.compose_command(plan, raw.preflight.compose_env(plan))

    def run(*args, **opts):
        return raw.docker(*command, *args, env=context, **opts)

    model = json.loads(run("config", "--format", "json", "--no-path-resolution", stage="render-stock-cassandra"))
    try:
        perform(storage(run))
    finally:
        raw.scoped_cleanup(run, PROJECT, plan, model)
        require(raw.list_inventory(raw.docker) == before, "foreign-inventory-changed")
        R["scoped_cleanup"] = True


if __name__ == "__main__":
    try:
        main()
        R["status"] = "passed"
    except (Exception, KeyboardInterrupt) as error:
        R["status"] = "failed"
        R["detail"] = str(error) if type(error) in {RuntimeError, raw.Blocked} else type(error).__name__
        R["location"] = [{"file": Path(frame.filename).name, "line": frame.lineno, "function": frame.name}
                         for frame in traceback.extract_tb(error.__traceback__)[-6:]]
    finally:
        R["cgroups_remaining"] = len(list(Path("/sys/fs/cgroup").glob(f"tachyron-cal-{os.environ['GITHUB_RUN_ID']}-*")))
        (E / "durable-capacity.json").write_text(json.dumps(R, indent=2)+"\n")
    raise SystemExit(0 if R["status"] == "passed" and R["cgroups_remaining"] == 0 else 1)
