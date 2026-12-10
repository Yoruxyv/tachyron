"""End-to-end single-slot reconciliation on a disposable three-broker topology."""
import importlib
import json
import os
import re
import shutil
import sys
import time
import traceback
from hashlib import sha256
from pathlib import Path
from types import SimpleNamespace

from scripts import compose_preflight as preflight
from scripts import compose_stream_cluster as product

import broker_feasibility as broker

raw = importlib.import_module("raw-lane")
REPORT = broker.REPORT
EVIDENCE = broker.EVIDENCE
PROJECT = broker.PROJECT
PYTHON = raw.PYTHON
NODES = ["broker", "broker2", "broker3"]
KEYS = EVIDENCE.parent / "probe-keys"
BUNDLE = EVIDENCE.parent / "private-cluster"
FILES = (preflight.ROOT / "compose.stream.yaml", product.OVERLAY)
CASSANDRA = ("--cassandra=db1", "--cassandra=db2", "--cassandra=db3")
APPLICATION = ["db1", "db2", "db3", "stream-init", "consumer", "worker1", "worker2"]


def need(condition, code):
    broker.need(condition, code)


def setup():
    dataset = EVIDENCE.parent / "dataset"
    dataset.mkdir(mode=0o700)
    raw.Image.new("RGB", (12, 8), "red").save(dataset / "red.png")
    return dataset, str(raw.uuid4())


def run(*args, stage="r3-compose-observation", source=None, timeout=50, accepted=(0,)):
    return raw.docker("compose", "--project-directory", str(Path.cwd()), "--project-name", PROJECT,
                      "--env-file", str(BUNDLE / "compose.env"), "-f", str(FILES[0]), "-f", str(FILES[1]),
                      "--profile", "stream", "--profile", "stream-tools",
                      *args, stage=stage, source=source, timeout=timeout, accepted=accepted)


def probe(action, *, allowed=(0,1)):
    script = Path(__file__).with_name("broker_probe.py").resolve()
    response = raw.docker(
        "run", "--rm", "--network", PROJECT+"_ingress", "--read-only", "--cap-drop", "ALL",
        "--security-opt", "no-new-privileges:true", "--user", f"{os.getuid()}:{os.getgid()}",
        "-v", f"{KEYS}:/keys:ro", "-v", f"{script}:/probe.py:ro",
        "-v", f"{EVIDENCE.parent/'client.whl'}:/client.whl:ro", "-e", "PYTHONPATH=/client.whl",
        broker.PROBE_IMAGE, "python", "-B", "/probe.py", action, *NODES, stage="independent-broker-"+action,
        timeout=35, accepted=allowed,
    )
    return json.loads(response)


def broker_resources():
    resources = {}
    for node in NODES:
        cid = raw.container(run, node)
        item, = json.loads(raw.docker("inspect", cid, stage="inspect-broker-mounts"))
        config = item["NetworkSettings"]
        observed_networks = {name: data["NetworkID"] for name, data in config["Networks"].items()}
        need(set(observed_networks) == {PROJECT+"_ingress", PROJECT+"_routes"}, "broker-network-membership")
        need(not item["HostConfig"]["PortBindings"] and item["HostConfig"]["ReadonlyRootfs"],
             "broker-exposed-or-writable")
        data, = [mount for mount in item["Mounts"] if mount["Destination"] == "/data"]
        need(data["Driver"] == "local", "nonlocal-broker-volume")
        by_dest = {mount["Destination"]: mount for mount in item["Mounts"]}
        for name, path in (("authorization.conf", BUNDLE/"authorization.conf"),
                           ("stream.conf", BUNDLE/"routes"/f"{node}.conf")):
            check = by_dest["/etc/nats/"+name]
            need(not check["RW"] and check["Source"] == str(path), "incorrect-credential-mount")
            need(path.stat().st_mode & 0o077 == 0, "nonprivate-broker-credentials")
        resources[node] = {"container":cid,"volume":data["Name"],"networks":observed_networks,"image":item["Image"]}
    need(len({item["volume"] for item in resources.values()}) == 3, "shared-store")
    network_list = raw.docker("network", "inspect", PROJECT+"_routes", stage="inspect-private-route-bridge")
    network, = json.loads(network_list)
    need(network["Internal"] and set(network["Containers"]) == {item["container"] for item in resources.values()},
         "route-bridge-attached-to-client")
    return resources


def op(*args, stage, accepted=(0,)):
    return raw.json_lines(run("run", "--rm", "--no-deps", "-T", "operator", "--user=operator",
        "--password-file=/run/operator-password", *args, stage=stage, timeout=38, accepted=accepted))


def offer(event_id, *, attach=False, replay=False, accepted=(0,)):
    source = ("--image=/producer/input",) if attach else ()
    replay_flags = ("--replay",) if replay else ()
    rows = raw.json_lines(run("run", "--rm", "--no-deps", "-T", "producer", "--user=producer1",
        "--password-file=/producer/password", "publish", "--outbox=/state", f"--event-id={event_id}",
        *source, *replay_flags, stage="invoke-product-producer", timeout=35, accepted=accepted))
    need(len(rows) == 1, "missing-stock-producer-receipt")
    return rows[0]


def outbox(key):
    need(bool(re.fullmatch("[0-9a-f]{32}", key)), "invalid-outbox-key")
    command = """import sys
from pathlib import Path
path = Path("/state") / (sys.argv[1] + ".receipt")
print(path.read_text())
"""
    return json.loads(raw.python_tool(run, "producer", key, stage="read-retained-outbox", source=command))


def retained():
    # Use the live NATS API independently of the application parser. The
    # broker-only probe's byte-specific phases apply to a different fixture.
    return probe("application-status")


def wait_retained(condition, timeout=75):
    bound = time.monotonic() + timeout
    while time.monotonic() < bound:
        data = retained()
        if condition(data):
            return data
        time.sleep(0.8)
    broker.stage("last-application-status", data)
    raise RuntimeError("application-broker-status")


def start(dataset):
    command = (sys.executable, "-m", "scripts.compose_stream_cluster", "--project", PROJECT,
               "--input", str(dataset/"red.png"))
    raw.execute(*command, "--config-dir", str(BUNDLE), stage="supported-fresh-cluster-start", timeout=710)
    occupied = BUNDLE.with_name("should-not-exist")
    refused = raw.execute(*command, "--config-dir", str(occupied), accepted=(1,),
                          stage="refuse-existing-cluster-namespace", timeout=80)
    need("BLOCKER cluster-destination:" in refused and not occupied.exists(), "namespace-refusal")
    broker.stage("fresh-start-and-refusal", {"namespace_reuse_refused": True})
    run("build", "producer", "operator", stage="build-pinned-tools", timeout=200)
    broker.prepare_probe(EVIDENCE.parent, BUNDLE, KEYS)
    observed = probe("credentials", allowed=(0,))
    broker.stage("private-route-and-client-auth", observed)
    retained = broker_resources()
    wait_retained(broker.all_current)
    broker.stage("storage-ring", raw.ring(run, PROJECT, ("db1", "db2", "db3")))
    rows = raw.json_lines(run("run", "--rm", "--no-deps", "-T", "-e", "TACHYRON_STREAM_BROKER_PROFILE=single",
        "operator", "--user=operator", "--password-file=/run/operator-password", "init",
        stage="single-profile-refuses-r3", accepted=(1,)))
    need(len(rows)==1 and rows[0].get("status")=="stopped", "single-profile-adopted-r3")
    return retained


def tests(first, dataset, before_broker_ids):
    offer1 = offer(first, attach=True)
    identities = raw.resources(PROJECT)
    key = offer1["event"]
    need(offer1["status"] == "accepted" and offer1["sequence"] == 1, "first-puback-missing")
    before = wait_retained(lambda d: d.get("messages") == 1 and d.get("floor") == 1)
    need(before["records"]["1"]["event"] == key, "first-retained-event-mismatch")
    leader = before["ingress"]["leader"]
    run("kill", "-s", "SIGKILL", leader, stage="interrupt-pinned-ingress-leader")
    elected = wait_retained(lambda d: d.get("messages") == 1 and d["ingress"]["leader"] != leader)
    need(before["records"] == elected["records"], "retained-event-changed-on-failover")
    confirmed1 = offer(first, replay=True)
    need(confirmed1["status"] == "accepted" and confirmed1["event"] == key and confirmed1["sequence"] == 2 and
         outbox(key)["sequence"] == 2, "outbox-replay-did-not-reconcile")
    broker.stage("leader-interruption-and-confirmed-replay", {"original":offer1,"before":before,
        "leader_killed":leader, "after":elected,"confirmed_retry":confirmed1})
    run("start", leader, stage="restore-third-replica")
    wait_retained(broker.all_current)
    verified = wait_retained(lambda d: d.get("floor") == 2 and d["ack_pending"] == d["pending"] == 0)
    need(verified["records"]["1"] == verified["records"]["2"], "duplicate-record-identity-mismatch")
    broker.stage("first-task-redelivery-settled", verified)
    run("stop", "-t", "12", "consumer", stage="pause-consumer-before-quorum-fault", timeout=55)
    before_refusal = retained()
    leader = before_refusal["ingress"]["leader"]
    stopped = [leader, next(node for node in NODES if node != leader)]
    run("kill", "-s", "SIGKILL", *stopped, stage="remove-broker-quorum")
    wait_retained(lambda d: "failure" in d)
    unknown, = op("status", stage="stock-operator-no-quorum", accepted=(1,))
    need(unknown.get("status") == "indeterminate", "operator-reported-verifiable-quorum")
    second = str(raw.uuid4())
    offer2 = offer(second, attach=True, accepted=(1,))
    key2 = offer2["event"]
    staged = outbox(key2)
    need(offer2["status"] == staged["status"] == "indeterminate" and staged["sequence"] is None,
         "no-quorum-offer-claimed-acceptance")
    run("start", *stopped, stage="restore-quorum")
    restored = wait_retained(broker.all_current)
    need(restored["messages"] == 2 and restored["floor"] == 2 and restored["records"] == before_refusal["records"],
         "unexpected-admission-during-lost-quorum")
    files = """import json, sys
from pathlib import Path
from tachyron.remote.ledger import connect
p = Path("/state/events") / sys.argv[1]
with connect(["db1", "db2", "db3"]) as state:
    print(json.dumps({"appeared":p.exists(), "cassandra_row":state.find_task(sys.argv[1], 0) is not None}))
"""
    state = json.loads(raw.python_tool(run, "operator", key2, stage="no-state-admission-without-quorum", source=files))
    need(not state["appeared"] and not state["cassandra_row"], "unconfirmed-event-created-coordinator-state")
    confirmed2 = offer(second)
    need(confirmed2["status"] == "accepted" and confirmed2["sequence"] == 3 and outbox(key2)["sequence"] == 3,
         "quorum-recovery-retry-did-not-confirm")
    broker.stage("quorum-refusal-and-explicit-retry", {"stopped": stopped, "operator": unknown, "offer": offer2,
                 "outbox": staged, "restored": restored, "retry": confirmed2, "state": state})
    consumer_id = raw.container(run, "consumer")
    run("up", "-d", "--no-deps", "--no-build", "--no-recreate", "consumer", stage="explicitly-resume-stock-consumer")
    resumed_id = raw.container(run, "consumer")
    need(consumer_id == resumed_id, "resume-recreated-consumer")
    broker.stage("same-container-explicit-resume", {"consumer_id":resumed_id, "same_container":True})
    drain = wait_retained(lambda d: d.get("floor") == 3 and d["ack_pending"] == d["pending"] == 0)
    logs = raw.json_lines(run("logs", "--no-log-prefix", "--no-color", "consumer", stage="read-stock-delivery-receipts"))
    ack = {row["sequence"]: row for row in logs if row.get("status") == "acknowledged"}
    need(set(ack) == {1, 2, 3} and all(row["outcome"] == "succeeded" for row in ack.values()),
         "stock-delivery-not-terminal")
    need(ack[1]["digest"] == ack[2]["digest"] and ack[1]["attempt"] == ack[2]["attempt"],
         "duplicate-logical-result")
    run("stop", "-t", "12", "consumer", stage="pause-application-for-audit", timeout=60)
    audit = op("inspect", "--state=/state", *CASSANDRA, "--start=1", "--through=3", stage="paused-stock-cassandra-audit")
    need(audit == [{"sequence": seq, "event": key if seq < 3 else key2, "status": "terminal", "outcome": "succeeded"}
                   for seq in (1, 2, 3)], "paused-audit-conflict")
    files = EVIDENCE.parent / "copied"
    files.mkdir()
    outputs = []
    rows = []
    for ordinal, workload in enumerate((key, key2)):
        row, = json.loads(raw.python_tool(run, "operator", "ledger", workload, "1", stage="independent-cassandra-row"))
        seq = 1 if ordinal == 0 else 3
        need(row["state"] == "succeeded" and row["digest"] == ack[seq]["digest"] and row["worker"] in {"worker1", "worker2"},
             "independent-cassandra-row-mismatch")
        row["workload"] = workload
        rows.append(row)
        target = files / str(ordinal)
        target.mkdir()
        run("cp", f"consumer:/state/events/{workload}/results/.", str(target), stage="copy-committed-image")
        item, = target.iterdir()
        outputs.append(raw.protected_png(item, EVIDENCE, ordinal, dataset / "red.png", row["digest"], row["size"]))
    broker.stage("terminal-ledger-output-and-broker-reconciliation", {"broker": drain, "ack": ack, "audit": audit,
                 "independent_rows": rows, "outputs": outputs})
    later = raw.resources(PROJECT)
    need(identities == later and broker_resources() == before_broker_ids, "retained-resources-changed")
    broker.stage("retained-identities", later)


def main():
    before = raw.list_inventory(raw.docker)
    REPORT["initial"] = before
    REPORT["runtime"] = {"docker":broker.docker("version","--format","{{.Server.Version}}"),
        "compose":broker.docker("compose","version","--short"), "platform":os.uname().machine}
    try:
        need(broker.execute("git", "rev-parse", "HEAD").stdout.strip() == broker.PRODUCT, "product-revision")
        dataset, first = setup()
        try:
            before_brokers = start(dataset)
            tests(first, dataset, before_brokers)
        finally:
            if (BUNDLE/"compose.env").exists():
                model = json.loads(run("config", "--format", "json", stage="render-model-for-scoped-cleanup"))
                raw.scoped_cleanup(run, PROJECT, SimpleNamespace(files=FILES), model)
    except (Exception, KeyboardInterrupt) as error:
        REPORT["failure"] = str(error) if type(error) in {RuntimeError, raw.Blocked} else type(error).__name__
        REPORT["failure_location"] = [
            {"module": Path(frame.filename).name, "line": frame.lineno, "function": frame.name}
            for frame in traceback.extract_tb(error.__traceback__)[-4:]
        ]
    finally:
        REPORT["final"] = raw.list_inventory(raw.docker)
        REPORT["passed"] = not REPORT.get("failure") and REPORT["initial"] == REPORT["final"]
        REPORT["application_steps"] = raw.REPORT["steps"]
        broker.save()
    return 0 if REPORT["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
