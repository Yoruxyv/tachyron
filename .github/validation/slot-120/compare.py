"""Matched single-broker stream slots and a separate fault lane."""

from contextlib import contextmanager
from hashlib import sha256
import io
import json
import os
from pathlib import Path
import re
import sys
from time import monotonic, perf_counter, sleep
from uuid import UUID

from PIL import Image

KIT = Path(os.environ["RAW_KIT"])
sys.path.insert(0, str(KIT))
import importlib.util
spec = importlib.util.spec_from_file_location("stock", KIT / "raw-lane.py")
raw = importlib.util.module_from_spec(spec)
spec.loader.exec_module(raw)

EVIDENCE = Path(os.environ["EVIDENCE"])
WORK = EVIDENCE.parent
PIPE = ("db1", "db2", "db3", "broker", "consumer", "worker1", "worker2")
R = {"steps": raw.REPORT["steps"], "product": os.environ["PRODUCT_SHA"],
     "harness": os.environ["GITHUB_SHA"], "lane": os.environ["LANE"], "arms": {}}
SOURCES = ("large", "small", "small", "large", "small", "large", "small", "large")


def require(ok, stage):
    raw.require(ok, stage)


def inputs(private):
    entries = {}
    for label, size in (("small", 192), ("large", 4000)):
        png = private / "producer" / f"{label}.png"
        with Image.new("RGB", (size, size), (40, 128, 232)) as image:
            for i in range(8):
                image.paste((31 * i, 24 * (7-i), 145 - 10*i),
                            (i*size//8, i*size//10, (i+1)*size//8, size))
            image.save(png)
        raw.chmod_acl(png, "r--")
        content = png.read_bytes()
        require(len(content) < 2**20, "fixture-input-exceeds-cap")
        evidence = EVIDENCE / f"input-{label}.png"
        evidence.write_bytes(content)
        with Image.open(io.BytesIO(content)) as opened:
            expected = opened.convert("RGB").resize((256, 256), Image.Resampling.LANCZOS).convert("L")
        entries[label] = {"sha256": sha256(content).hexdigest(), "bytes": len(content),
                          "pixel_sha256": sha256(expected.tobytes()).hexdigest()}
    require(sum(entries[name]["bytes"] + 513 for name in (*SOURCES, "small", "large")) < 16*2**20,
            "planned-stock-broker-byte-cap")
    return entries


class Project:
    def __init__(self, arm, slots, fault=False):
        self.label = arm
        self.name = f"tachyron-stock-{os.environ['GITHUB_RUN_ID']}-slots-{os.environ['LANE']}-{arm}"
        require(re.fullmatch(r"tachyron-stock-[0-9]+-slots-[a-z0-9-]+", self.name), "invalid-project")
        self.area = WORK / arm
        self.area.mkdir(mode=0o700)
        require(not any(raw.resources(self.name).values()), "project-already-exists")
        self.before = raw.list_inventory(raw.docker)
        env, _, _ = raw.prepare_fixture(self.area, "stream")
        self.entries = inputs(self.area / "private")
        self.receipts = []
        self.before_images = set(raw.image_inventory(raw.docker))
        self.plan = raw.preflight.deployment_selection("stream", self.name, False, False, False, env)
        flags = []
        if slots == 2:
            flags += [str(Path("compose.stream.two-slots.yaml").resolve())]
        if fault:
            flags += [str(self.proof_overlay())]
        self.extra = tuple(part for name in flags for part in ("-f", name))
        self.files = [*map(str, self.plan.files), *flags]
        config = raw.preflight.compose_env(self.plan)
        self.active, self.active_env = raw.preflight.compose_command(self.plan, config)
        self.full, self.full_env = raw.preflight.compose_command(self.plan, config, stream_tools=True)
        self.model = json.loads(self.tools("config", "--format", "json", "--no-path-resolution",
                                           stage="render-matched-selection"))
        require(self.model["name"] == self.name, "render-ownership")
        self.limits = {n: [self.model["services"][n]["mem_limit"], self.model["services"][n]["cpus"]]
                       for n in PIPE}
        require(all(not self.model["services"][n].get("ports") for n in PIPE), "unexpected-host-publication")
        self.resume_ids = None

    def proof_overlay(self):
        folder = self.area / "proof"
        folder.mkdir(mode=0o755)
        folder.chmod(0o755)
        (folder / "fault.py").write_bytes(Path(__file__).with_name("fault.py").read_bytes())
        (folder / "inputs.json").write_text(json.dumps(self.entries), encoding="utf-8")
        for path in folder.iterdir():
            path.chmod(0o644)
        services = {}
        for name in ("consumer", "worker1", "worker2"):
            service = {"entrypoint": ["/app/.venv/bin/python", "/proof/fault.py", name],
                       "volumes": [f"{folder}:/proof:ro"]}
            if name == "consumer":
                service["restart"] = "no"
            services[name] = service
        path = self.area / "fault.yaml"
        path.write_text(json.dumps({"services": services}), encoding="utf-8")
        return path

    def run(self, *args, **opts):
        return raw.docker(*self.active, *self.extra, *args, env=self.active_env, **opts)

    def tools(self, *args, **opts):
        return raw.docker(*self.full, *self.extra, *args, env=self.full_env, **opts)

    def start(self):
        self.run("up", "-d", "--build", stage="start-warmed-stack", timeout=680)
        self.tools("build", "producer", "operator", stage="build-existing-tools", timeout=180)
        return self.status()

    def operator(self, *args, **opts):
        return self.tools("run", "--rm", "--no-deps", "-T", "operator", "--user=operator",
                          "--password-file=/run/operator-password", *args, **opts)

    def status(self):
        result, = raw.json_lines(self.operator("status", stage="broker-status"))
        return result

    def offer(self, number, source, replay=False):
        payload = ("--replay",) if replay else (f"--image=/producer/{source}.png",)
        receipt, = raw.json_lines(self.tools(
            "run", "--rm", "--no-deps", "-T", "producer", "--user=producer1",
            "--password-file=/producer/password", "publish", "--outbox=/state",
            f"--event-id={UUID(int=number)}", *payload, stage="stock-producer-offer",
        ))
        require(receipt["status"] == "accepted" and receipt["sequence"] == len(self.receipts)+1
                and receipt["digest"] == self.entries[source]["sha256"], "unconfirmed-offer")
        self.receipts.append({**receipt, "source": source})
        return receipt

    def logs(self, service):
        return raw.json_lines(self.run("logs", "--no-log-prefix", "--no-color", service, stage="phase-log"))

    def until(self, predicate, seconds, reason):
        limit = monotonic() + seconds
        while monotonic() < limit:
            result = predicate()
            if result:
                return result
            sleep(0.15)
        raise raw.Blocked(reason)

    def acknowledged(self, through):
        rows = [row for row in self.logs("consumer") if row.get("status") == "acknowledged"]
        require(all(row["outcome"] == "succeeded" for row in rows), "non-success-receipt")
        return rows if {row["sequence"] for row in rows} >= set(through) else None

    def anchor(self):
        rows = {}
        for name in PIPE:
            ident = raw.container(self.run, name)
            pid = int(raw.docker("inspect", "--format", "{{.State.Pid}}", ident, stage="owned-service-pid"))
            if not pid:
                continue
            relative = next(row.split(":", 2)[2] for row in Path(f"/proc/{pid}/cgroup").read_text().splitlines()
                            if row.startswith("0::"))
            cg = (Path("/sys/fs/cgroup") / relative.lstrip("/")).resolve()
            require(cg.is_relative_to("/sys/fs/cgroup") and cg != Path("/sys/fs/cgroup"), "cgroup-scope")
            cpu = dict(row.split() for row in (cg / "cpu.stat").read_text().splitlines())
            rows[name] = {"cpu_usec": int(cpu["usage_usec"]), "memory_peak": int((cg / "memory.peak").read_text()),
                          "memory_limit": int((cg / "memory.max").read_text())}
        return rows

    def verify(self, acks):
        self.run("stop", "--timeout", "20", "consumer", stage="pause-for-paused-inspect", timeout=75)
        status = self.status()
        require(status["pending"] == status["ack_pending"] == 0, "outstanding-audited-work")
        audit = raw.json_lines(self.operator("inspect", "--state=/state", "--cassandra=db1",
                       "--cassandra=db2", "--cassandra=db3", "--start=1",
                       f"--through={len(self.receipts)}", stage="authoritative-paused-audit"))
        require(len(audit) == len(self.receipts) and all(row["status"] == "terminal" and row["outcome"] == "succeeded"
                for row in audit), "paused-audit-nonterminal")
        where = self.area / "copied"
        where.mkdir()
        self.run("cp", "consumer:/state/events/.", str(where), stage="copy-committed-outputs")
        acks = {row["sequence"]: row for row in acks}
        verify = []
        for offered, inspected in zip(self.receipts, audit, strict=True):
            sequence = offered["sequence"]
            outcome = acks[sequence]
            require(offered["event"] == outcome["event"] == inspected["event"]
                    and sequence == inspected["sequence"], "event-reconciliation")
            output, = (where / offered["event"] / "results").iterdir()
            content = output.read_bytes()
            with Image.open(io.BytesIO(content)) as opened:
                require((opened.format, opened.mode, opened.size) == ("PNG", "L", (256, 256)), "output-encoding")
                digest = sha256(opened.tobytes()).hexdigest()
            require(sha256(content).hexdigest() == outcome["digest"]
                    and digest == self.entries[offered["source"]]["pixel_sha256"], "independent-pixels-or-durable-digest")
            name = f"{self.label}-{sequence:02}.png"
            (EVIDENCE / name).write_bytes(content)
            verify.append({"file": name, "sequence": sequence, "input": offered["source"],
                           "event": offered["event"], "sha256": outcome["digest"], "pixel_sha256": digest,
                           "attempt": outcome["attempt"]})
        sizes = {}
        for volume in raw.resources(self.name)["volume"]:
            require(volume in raw.expected_names(self.model, "volumes"), "unowned-sized-volume")
            info, = json.loads(raw.docker("volume", "inspect", volume, stage="owned-disk-source"))
            path = Path(info["Mountpoint"])
            require(info["Labels"][raw.LABEL] == self.name and path.name == "_data" and path.parent.name == volume,
                    "unowned-sized-path")
            sizes[volume.removeprefix(self.name+"_")] = int(raw.execute(
                "sudo", "-n", "du", "-sk", "--", str(path), stage="owned-allocated-bytes").split()[0])*1024
        return {"outputs": verify, "audit": audit, "broker_final": status, "allocated_volume_bytes": sizes,
                "producer_receipts": self.receipts, "consumer_receipts": list(acks.values())}

    def close(self):
        owned = raw.resources(self.name)
        require(set(owned["volume"]) <= raw.expected_names(self.model, "volumes"), "foreign-volume")
        for ident in owned["container"]:
            labels = raw.view(ident, ".Config.Labels")
            require(labels[raw.LABEL] == self.name
                    and labels["com.docker.compose.service"] in self.model["services"]
                    and labels["com.docker.compose.project.config_files"].split(",") == self.files,
                    "foreign-container")
        for network in owned["network"]:
            row, = json.loads(raw.docker("network", "inspect", network, stage="verified-owned-network"))
            require(row["Labels"][raw.LABEL] == self.name and row["Name"] in raw.expected_names(self.model, "networks")
                    and set(row["Containers"] or {}) <= set(owned["container"]), "foreign-network")
        for volume in owned["volume"]:
            attached = raw.docker("container", "ls", "-aq", "--no-trunc", "--filter", f"volume={volume}").splitlines()
            require(set(attached) <= set(owned["container"]), "foreign-volume-attachment")
        if any(owned.values()):
            self.tools("down", "--volumes", "--timeout", "20", stage="dispose-owned-project", timeout=140)
        require(not any(raw.resources(self.name).values()) and self.before == raw.list_inventory(raw.docker),
                "scoped-cleanup-or-unrelated-inventory")
        require(self.before_images <= set(raw.image_inventory(raw.docker)), "unrelated-images")
        R["arms"][self.label]["scoped_cleanup"] = True


@contextmanager
def owned(label, slots, fault=False):
    project = Project(label, slots, fault)
    R["arms"][label] = {"configuration": project.limits, "inputs": project.entries,
                       "published_ports": False, "exact_files": [Path(x).name for x in project.files]}
    try:
        yield project, R["arms"][label]
    finally:
        project.close()


def measure(label, slots):
    with owned(label, slots) as (fixture, row):
        require(fixture.start()["retained"] == 0, "fresh-broker")
        fixture.offer(1, "small")
        fixture.offer(2, "large")
        fixture.until(lambda: fixture.acknowledged((1,2)), 100, "warmup-drain")
        fixture.run("stop", "--timeout", "20", "consumer", stage="pause-for-bounded-prefill")
        for number, name in enumerate(SOURCES, 3):
            fixture.offer(number, name)
        prefill = fixture.status()
        require(prefill["pending"] == len(SOURCES) and prefill["ack_pending"] == 0
                and prefill["ack_floor"] == 2, "prefill-not-ready")
        row["prefill"] = prefill
        row["before_cgroup"] = fixture.anchor()
        start = perf_counter()
        fixture.run("start", "consumer", stage="start-timed-ready-consumer")
        rows = fixture.until(lambda: fixture.acknowledged(range(1, len(fixture.receipts)+1)), 170,
                             "timed-workload-not-completed")
        row["seconds"] = perf_counter() - start
        row["unique_events_per_second"] = len(SOURCES)/row["seconds"]
        row["ack_order"] = [record["sequence"] for record in rows]
        row["after_cgroup"] = fixture.anchor()
        require(set(row["after_cgroup"]) == set(PIPE), "missing-cgroup-sample")
        require(all(values["memory_peak"] < values["memory_limit"] for values in row["after_cgroup"].values()),
                "observed-cgroup-memory-cap")
        row.update(fixture.verify(rows))


def fault_lane():
    with owned("fault", 2, True) as (fixture, row):
        fixture.start()
        expect = fixture.area / "proof"
        a = fixture.offer(1, "large")
        marker = lambda name, key: any(x.get("test") == key for x in fixture.logs(name))
        fixture.until(lambda: marker("worker1", "claim-gated"), 60, "first-claim-not-observed")
        b = fixture.offer(2, "small")
        fixture.until(lambda: marker("worker2", "claim-gated"), 60, "second-claim-not-observed")
        row["overlap"] = {"first": a["event"], "second": b["event"], "active_claims_gated": 2}
        (expect / "release-worker2").touch()
        fixture.until(lambda: fixture.acknowledged((2,)), 60, "independent-second-ack")
        row["broker_after_second_ack"] = fixture.status()
        require(row["broker_after_second_ack"]["ack_floor"] < 2, "unsafe-ack-floor")
        third = fixture.offer(1, "large", replay=True)
        require(third["event"] == a["event"], "duplicate-logical-key")
        fixture.until(lambda: any(x.get("status") == "duplicate_parked" and x.get("sequence") == 3
                                  for x in fixture.logs("consumer")), 30, "matching-duplicate-did-not-park")
        worker = raw.container(fixture.run, "worker1")
        consumer = raw.container(fixture.run, "consumer")
        row["before_interrupt_owned"] = raw.resources(fixture.name)
        require(worker in row["before_interrupt_owned"]["container"] and consumer in row["before_interrupt_owned"]["container"],
                "interruption-target-ownership")
        raw.docker("kill", "--signal", "KILL", worker, stage="interrupt-owned-worker-before-upload")
        (expect / "release-worker1").touch()
        fixture.run("start", "worker1", stage="restart-same-worker")
        fixture.until(lambda: marker("consumer", "confirmed-before-ack"), 110, "commit-before-ack-gate-not-observed")
        require(fixture.acknowledged((1,)) is None, "ack-before-interruption")
        raw.docker("kill", "--signal", "KILL", consumer, stage="interrupt-owned-consumer-after-confirmed-commit")
        fixture.run("start", "consumer", stage="restart-same-consumer-and-volumes")
        rows = fixture.until(lambda: fixture.acknowledged((1,2,3)), 100, "same-sequence-recovery")
        row["after_interrupt_owned"] = raw.resources(fixture.name)
        require(row["after_interrupt_owned"] == row["before_interrupt_owned"], "owned-state-identity-changed")
        row.update(fixture.verify(rows))
        first, _, duplicate = row["outputs"]
        require(first["sha256"] == duplicate["sha256"] and first["attempt"] >= 2
                and duplicate["attempt"] == first["attempt"], "retry-or-duplicate-terminal-proof")
        row["ack_order"] = [result["sequence"] for result in rows]


def main():
    try:
        runner = json.loads((EVIDENCE / "runner.json").read_text())
        require(runner["status"] == "qualified" and runner["product_sha"] == R["product"], "stock-runner-pin")
        if R["lane"] == "fault":
            fault_lane()
        else:
            index = int(R["lane"])
            for slots in ((1,2) if index % 2 == 0 else (2,1)):
                measure(f"slots{slots}", slots)
            first, second = R["arms"]["slots1"], R["arms"]["slots2"]
            require(first["configuration"] == second["configuration"], "resource-model-mismatch")
            require([x["sha256"] for x in first["outputs"]] == [x["sha256"] for x in second["outputs"]],
                    "paired-output-byte-mismatch")
        R["status"] = "passed"
        return 0
    except Exception as error:
        R["status"] = "failed"
        R["diagnostic"] = str(error) if isinstance(error, raw.Blocked) else type(error).__name__
        print("Bounded stream validation:", R["diagnostic"])
        return 1
    finally:
        (EVIDENCE / "lane.json").write_text(json.dumps(R, indent=2) + "\n", encoding="utf-8")


if __name__ == "__main__":
    raise SystemExit(main())
