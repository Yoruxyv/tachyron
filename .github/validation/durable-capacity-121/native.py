"""Bounded #121 feasibility: real mTLS workers, advisory-only calibration."""
from collections import Counter, defaultdict
from contextlib import contextmanager, ExitStack
from hashlib import sha256
import json
import os
from pathlib import Path
import platform
from statistics import median
import subprocess
import sys
import time

import grpc
from PIL import Image, ImageDraw
from tachyron.processing import build_manifest
from tachyron.processing.processor import output_filename
from tachyron.remote import wire
from tachyron.remote.coordinator import Batch, listener

sys.path.insert(0, str(Path("apps/server/tests").resolve()))
from test_remote_workers import issue, call, registration

ROOT = Path(os.environ["EVIDENCE"]).parent
EVIDENCE = Path(os.environ["EVIDENCE"])
GIT = os.environ["PRODUCT_SHA"]
RUN = os.environ["GITHUB_RUN_ID"]
HOST_CPUS = sorted(os.sched_getaffinity(0))
ROSTER = ("fast", "slow")
CPU = {"fast": 100000, "slow": 35000}
MEMORY = 768 * 2**20
FIXED = ("fast",)
TRANSFORM = wire.transform(wire.PIPELINE)
SMALL, LARGE = "small", "large"
REPORT = {"product": GIT, "harness": os.environ["GITHUB_SHA"], "run": RUN,
          "limits": {"one_slot_per_worker": True, "worker_cpu_us_per_100ms": CPU,
                     "worker_memory_bytes": MEMORY, "max_trial_seconds": 70,
                     "max_work_items": 12, "max_probe_items": 8,
                     "max_trial_output_bytes": 4 * 2**20}}


def require(passed, rule):
    if not passed:
        raise RuntimeError(rule)


def text(command, *, data=None, timeout=12):
    result = subprocess.run(command, input=data, capture_output=True, text=True, timeout=timeout)
    require(result.returncode == 0, "owned-host-operation-failed")
    return result.stdout.strip()


def build_dataset(name, n, offset, heavy_only=False):
    folder = ROOT / name
    folder.mkdir()
    ref, sizes = {}, {}
    for index in range(n):
        heavy = heavy_only or index % 2 == 1
        bucket = LARGE if heavy else SMALL
        size = (3000 + ((index + offset) % 5) * 160, 2500 + ((index + offset) % 3) * 220) if heavy else (224, 256)
        label = f"{index:02}-{bucket}." + ("jpg" if heavy else "png")
        path = folder / label
        with Image.new("RGB", size, (55, 130, 215)) as canvas:
            draw = ImageDraw.Draw(canvas)
            for i in range(120):
                x = (i * 193 + (index + offset) * 27) % size[0]
                y = (i * 131 + (index + offset) * 179) % size[1]
                color = ((i * 7 + index) % 256, (i * 19 + offset) % 256, i * 151 % 256)
                draw.rectangle((x, y, min(size[0], x + size[0] // 5),
                               min(size[1], y + size[1] // 6)), fill=color)
            canvas.save(path, quality=82)
        with Image.open(path) as source:
            ready = source.convert("RGB").resize((256, 256), Image.Resampling.LANCZOS).convert("L")
            pixels = sha256(ready.tobytes()).hexdigest()
        ref[label] = {"class": bucket, "pixels": pixels, "sha256": sha256(path.read_bytes()).hexdigest()}
        sizes[label] = {"dimension": list(size), "encoded_bytes": path.stat().st_size}
    require(n <= 40 and sum(p["encoded_bytes"] for p in sizes.values()) < 20 * 2**20, "fixture-input-cap")
    REPORT.setdefault("inputs", {})[name] = {"entries": ref, "sizes": sizes}
    return build_manifest(folder), ref


class ObservedBatch(Batch):
    """Pass through the real coordinator and record only successful claim durations."""

    def __init__(self, *args):
        super().__init__(*args)
        self.start = 0.0
        self.assignment = {}
        self.samples = []

    def _assign(self, worker, session):
        result = super()._assign(worker, session)
        self.assignment[result.token] = time.monotonic()
        return result

    def _settle(self, claim, state, digest="", size=0):
        super()._settle(claim, state, digest, size)
        if state == "succeeded":
            self.samples.append({"worker": claim.worker, "image": claim.entry.relative_path,
                                 "class": Path(claim.entry.relative_path).stem.split("-")[-1],
                                 "sha256": digest, "seconds": time.monotonic() - self.assignment[claim.token]})


@contextmanager
def group(token, slot, quota):
    path = Path("/sys/fs/cgroup") / f"tachyron-cal-{RUN}-{token}-{slot}"
    require(not path.exists(), "group-already-exists")
    text(["sudo", "-n", "mkdir", str(path)])
    try:
        for name, value in (("cpu.max", f"{quota} 100000"), ("memory.max", str(MEMORY)), ("pids.max", "96")):
            text(["sudo", "-n", "tee", str(path / name)], data=value + "\n")
            require((path/name).read_text().strip() == value, "unverified-cgroup-bound")
        yield path
    finally:
        require(not (path/"cgroup.procs").read_text().strip(), "owned-group-not-empty")
        text(["sudo", "-n", "rmdir", str(path)])


def read_cgroup(path):
    cpu = dict(line.split() for line in (path / "cpu.stat").read_text().splitlines())
    memory = dict(line.split() for line in (path / "memory.events").read_text().splitlines())
    return {"quota_us": int((path / "cpu.max").read_text().split()[0]),
            "cpu_usec": int(cpu["usage_usec"]), "throttled_usec": int(cpu["throttled_usec"]),
            "memory_peak_bytes": int((path / "memory.peak").read_text()),
            "oom_kills": int(memory["oom_kill"]), "memory_cap_bytes": MEMORY}


def launch(group_path, cpu, *command):
    return subprocess.Popen([sys.executable, str(Path(__file__).with_name("worker.py")), str(group_path),
                             str(cpu), *command], start_new_session=True,
                            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def stop(handles, paths):
    # A trial owns these process groups and cgroups. Stop the entire worker
    # trees, including spawned processing children, before removing the groups.
    import signal
    for proc in handles:
        if proc.poll() is None:
            os.killpg(proc.pid, signal.SIGTERM)
    for proc in handles:
        try:
            proc.wait(timeout=4)
        except subprocess.TimeoutExpired:
            os.killpg(proc.pid, signal.SIGKILL)
            proc.wait(timeout=4)
    for path in paths:
        if (path/"cgroup.procs").read_text().strip():
            text(["sudo", "-n", "tee", str(path/"cgroup.kill")], data="1\n")
            deadline = time.monotonic() + 4
            while (path/"cgroup.procs").read_text().strip() and time.monotonic() < deadline:
                time.sleep(0.02)


def peers():
    private = ROOT / "credentials"
    private.mkdir(mode=0o700, exist_ok=True)
    ca, server = issue("ca"), None
    server = issue("localhost", ca)
    keys = {name: issue(name, ca) for name in (*ROSTER, "foreign")}
    (private / "ca").write_bytes(ca.pem())
    (private / "server.pem").write_bytes(server.pem())
    (private / "server.key").write_bytes(server.key())
    for name, key in keys.items():
        (private / f"{name}.pem").write_bytes(key.pem())
        (private / f"{name}.key").write_bytes(key.key())
    tls = grpc.ssl_server_credentials([(server.key(), server.pem())], ca.pem(), require_client_auth=True)
    return private, ca, keys, tls

