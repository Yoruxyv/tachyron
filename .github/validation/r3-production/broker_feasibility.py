"""Validate three stock brokers on a disposable Linux Actions VM."""
import ast
import hashlib
import json
import os
import re
import secrets
import shutil
import subprocess
import sys
import time
import tomllib
import urllib.request
from pathlib import Path

HOME = Path(os.environ["RUNNER_TEMP"]) / "jetstream-fixture"
EVIDENCE = Path(os.environ["EVIDENCE"])
PRODUCT = os.environ["PRODUCT_SHA"]
NODES = ["broker1", "broker2", "broker3"]
PROJECT = "tachyron-r3-" + os.environ["GITHUB_RUN_ID"] + "-" + os.environ["GITHUB_RUN_ATTEMPT"]
ROUTE = 6222
ROLES = ["operator", "producer1", "consumer"]
REPORT = {"product": PRODUCT, "stages": [], "project": PROJECT}


def save():
    (EVIDENCE / "broker-evidence.json").write_text(json.dumps(REPORT, indent=2) + "\n")


def need(condition, code):
    if not condition:
        raise RuntimeError(code)


def execute(*args, timeout=18, check=True):
    result = subprocess.run(args, capture_output=True, text=True, timeout=timeout, check=False)
    if check:
        need(result.returncode == 0, "failed-" + "-".join(args[:2]))
    return result


def docker(*args, **options):
    return execute("docker", *args, **options).stdout.strip()


def compose(*args, **options):
    return execute("docker", "compose", "--project-name", PROJECT, "--file", str(HOME / "compose.json"),
                   *args, **options)


def checksum(data):
    return hashlib.sha256(data).hexdigest()


def inventory():
    return {kind: sorted(docker(kind, "ls", *flags, "--quiet").splitlines()) for kind, flags in (
        ("container", ["--all", "--no-trunc"]), ("network", ["--no-trunc"]), ("volume", []))}


def prepare_probe(root, bundle, credentials):
    credentials.mkdir(mode=0o700)
    for role, key in (("consumer","consumer.password"), ("operator","operator.password"), ("producer1","producer/password")):
        secret=credentials/role
        secret.write_bytes((bundle/key).read_bytes())
        secret.chmod(0o600)
    sources = ["nats.stream.conf","compose.stream.yaml","compose.stream.cluster.yaml",
               "scripts/compose_stream_cluster.py","apps/server/uv.lock","apps/server/Dockerfile.distributed"]
    REPORT["stock_inputs"] = {name:checksum(Path(name).read_bytes()) for name in sources}
    locked, = [data for data in tomllib.loads(Path("apps/server/uv.lock").read_text())["package"] if data["name"]=="nats-py"]
    wheel, = locked["wheels"]
    with urllib.request.urlopen(wheel["url"],timeout=20) as response:
        package=response.read(1_000_000)
    need("sha256:"+checksum(package)==wheel["hash"],"locked-client-integrity")
    (root/"client.whl").write_bytes(package)
    docker("pull",PROBE_IMAGE,timeout=120)


def stage(name, data):
    REPORT["stages"].append({"name": name, "observed": data})
    save()


def all_current(data):
    return all(name in data and len(data[name]["followers"]) == 2 and all(
        peer["current"] and not peer["offline"] for peer in data[name]["followers"].values())
               for name in ("ingress", "advisories", "consumer"))


PROBE_IMAGE = Path("apps/server/Dockerfile.distributed").read_text().splitlines()[0].split()[1]
