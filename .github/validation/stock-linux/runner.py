"""Qualification for a disposable, branch-scoped hosted Linux job."""
from hashlib import sha256
import json
import os
from pathlib import Path
import platform
import re
import shutil
import socket
import subprocess
import sys
from uuid import uuid4

GIB = 2**30
CAMPAIGN = "org.tachyron.stock-linux-campaign"
REPO = "Yoruxyv/tachyron"

class Blocked(RuntimeError):
    """A safe runner diagnosis without subprocess output."""

def require(condition, reason):
    if not condition:
        raise Blocked(reason)

def run(*args, reason):
    try:
        process = subprocess.run(args, capture_output=True, text=True, timeout=35, check=False)
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise Blocked(reason) from exc
    if process.returncode:
        raise Blocked(reason)
    return process.stdout.strip()

def verify_product(report):
    product = os.environ["PRODUCT_SHA"]
    require(re.fullmatch("[0-9a-f]{40}", product), "missing-immutable-product-sha")
    require(run("git", "rev-parse", "HEAD", reason="could-not-read-product") == product,
            "product-sha-mismatch")
    run("git", "diff", "--exit-code", "HEAD", "--", reason="product-checkout-dirty")
    paths = run("git", "ls-files", "compose*.yaml", reason="could-not-list-stock-compose").splitlines()
    require(paths, "no-stock-compose-files")
    report["product_sha"] = product
    report["harness_sha"] = os.environ["GITHUB_SHA"]
    report["compose_sha256"] = {path: sha256(Path(path).read_bytes()).hexdigest() for path in paths}

def validate_host():
    require(
        os.environ.get("GITHUB_ACTIONS") == "true"
        and os.environ.get("GITHUB_REPOSITORY") == REPO
        and os.environ.get("GITHUB_EVENT_NAME") == "push"
        and os.environ.get("GITHUB_RUN_ATTEMPT") == "1"
        and os.environ.get("RUNNER_OS") == "Linux"
        and os.environ.get("RUNNER_ARCH") == "X64"
        and re.fullmatch(r"refs/heads/test/stock-linux-[a-z0-9-]+", os.environ.get("GITHUB_REF", ""))
        and sys.platform == "linux"
        and platform.machine() in {"x86_64", "amd64"},
        "requires-designated-hosted-linux-job",
    )
    require(os.getuid() not in {0, 10001, 10002}, "need-distinct-linux-acl-identities")
    require(shutil.which("setfacl") and shutil.which("getfacl"), "missing-linux-acl-tools")

def docker_context():
    context = run("docker", "context", "show", reason="cannot-read-docker-context")
    host = run("docker", "context", "inspect", "--format", "{{.Endpoints.docker.Host}}",
               context, reason="cannot-read-docker-endpoint")
    require(host == "unix:///var/run/docker.sock", "not-stock-local-docker-socket")
    return context, host

def list_inventory(docker):
    return {
        kind: sorted(docker(kind, "ls", *options, "--quiet").splitlines())
        for kind, options in (
            ("container", ("--all", "--no-trunc")),
            ("volume", ()),
            ("network", ("--no-trunc",)),
        )
    }

def image_inventory(docker):
    # Ignore temporary dangling build manifests while retaining exact preexisting named images.
    rows = docker("image", "ls", "--all", "--no-trunc", "--digests", "--format",
                  '{{json .Repository}} {{json .Tag}} {{json .Digest}} {{json .ID}}')
    return sorted({row for row in rows.splitlines() if not row.startswith('"<none>" ')})

def port8000():
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as listener:
        try:
            listener.bind(("127.0.0.1", 8000))
        except OSError:
            return False
    return True

def version(value):
    found = re.match(r"^v?(\d+)\.(\d+)\.(\d+)", value)
    require(found, "unrecognized-tool-version")
    return tuple(int(part) for part in found.groups())

def mount_evidence(path):
    return {
        "filesystem": run("sudo", "-n", "findmnt", "-n", "-o", "FSTYPE", "--target", path,
                          reason="cannot-read-filesystem"),
        "available_bytes": int(run("sudo", "-n", "df", "-PB1", path,
                                   reason="cannot-read-free-disk").splitlines()[-1].split()[3]),
        "available_inodes": int(run("sudo", "-n", "df", "-Pi", path,
                                    reason="cannot-read-free-inodes").splitlines()[-1].split()[3]),
    }

def collect_runner(docker, context, endpoint):
    system, arch, cpus, total, root, security, pools = json.loads(docker(
        "info", "--format",
        '[{{json .OSType}},{{json .Architecture}},{{json .NCPU}},{{json .MemTotal}},'
        '{{json .DockerRootDir}},{{json .SecurityOptions}},{{json .DefaultAddressPools}}]'
    ))
    avail = re.search(r"(?m)^MemAvailable:\s+(\d+)", Path("/proc/meminfo").read_text())
    require(avail, "cannot-read-host-memory")
    engine = docker("version", "--format", "{{.Server.Version}}")
    compose = docker("compose", "version", "--short")
    return {
        "runner_image": os.environ.get("ImageVersion"), "runner_image_os": os.environ.get("ImageOS"),
        "host_kernel": platform.release(), "host_arch": platform.machine(), "host_uid": os.getuid(),
        "host_cpus": len(os.sched_getaffinity(0)), "host_available_memory_bytes": int(avail[1]) * 1024,
        "docker_context": context, "docker_endpoint": endpoint, "engine_os": system, "engine_arch": arch,
        "docker_cpus": cpus, "docker_memory_bytes": total, "docker_version": engine, "compose_version": compose,
        "user_namespaced": any("name=userns" in option for option in security or []),
        "rootless": any("name=rootless" in option for option in security or []),
        "reported_address_pools": pools, "workspace": mount_evidence(str(Path.cwd())),
        "docker_filesystem": mount_evidence(root), "dashboard_port_available": port8000(),
    }

def qualify(runner):
    require(runner["engine_os"] == "linux" and runner["engine_arch"] in {"x86_64", "amd64"},
            "unsupported-docker-platform")
    require(version(runner["docker_version"]) >= (28, 0, 0)
            and version(runner["compose_version"]) >= (2, 0, 0), "unsupported-docker-tooling")
    require(not runner["user_namespaced"] and not runner["rootless"], "unexpected-engine-permission-model")
    require(min(runner["host_cpus"], runner["docker_cpus"]) >= 4, "runner-cpu-too-small")
    require(min(runner["host_available_memory_bytes"], runner["docker_memory_bytes"]) >= 12 * GIB,
            "runner-memory-headroom")
    require(min(runner["workspace"]["available_bytes"], runner["docker_filesystem"]["available_bytes"])
            >= 20 * GIB, "runner-disk-below-campaign-target")
    require(runner["dashboard_port_available"], "dashboard-port-busy")

def probe_addresses(docker, count, report):
    label = uuid4().hex[:12]
    probes = []
    report["default_bridge_probes"] = []
    try:
        for index in range(count):
            name = f"tachyron-stock-pool-{label}-{index}"
            ident = docker("network", "create", "--driver", "bridge", "--label", f"{CAMPAIGN}={label}", name,
                           reason="stock-default-address-pool-unavailable")
            require(re.fullmatch("[a-f0-9]{64}", ident), "unrecognized-probe-id")
            probes.append((name, ident))
            row, = json.loads(docker("network", "inspect", ident))
            report["default_bridge_probes"].append({
                "id": ident, "name": name, "subnets": [item["Subnet"] for item in row["IPAM"]["Config"]]
            })
    finally:
        for name, ident in reversed(probes):
            row, = json.loads(docker("network", "inspect", ident))
            require(row["Id"] == ident and row["Name"] == name and row["Labels"].get(CAMPAIGN) == label
                    and not row["Containers"], "ambiguous-probe-cleanup")
            docker("network", "rm", ident, reason="probe-cleanup-failed")

def main():
    report = {}
    path = Path(os.environ["EVIDENCE"]) / "runner.json"
    try:
        validate_host()
        verify_product(report)
        context, endpoint = docker_context()
        require(context == "default", "unexpected-stock-docker-context")
        def docker(*args, reason="docker-observation-failed"):
            return run("docker", "--context", context, *args, reason=reason)
        report["runner"] = collect_runner(docker, context, endpoint)
        qualify(report["runner"])
        count = int(os.environ["STOCK_BRIDGES"])
        require(count in {4, 5}, "unknown-lane-bridge-count")
        report["before_probes"] = list_inventory(docker)
        images = image_inventory(docker)
        try:
            probe_addresses(docker, count, report)
        finally:
            report["after_probes"] = list_inventory(docker)
            require(report["after_probes"] == report["before_probes"], "probe-changed-foreign-inventory")
            require(image_inventory(docker) == images, "probe-changed-existing-images")
        report["status"] = "qualified"
        print("Stock runner qualified.")
    except (Blocked, KeyError, TypeError, ValueError) as exc:
        report["status"] = "blocked"
        report["diagnostic"] = str(exc) if isinstance(exc, Blocked) else type(exc).__name__
        print(f"Stock runner blocked: {report['diagnostic']}")
        return 1
    finally:
        path.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    return 0

if __name__ == "__main__":
    raise SystemExit(main())
