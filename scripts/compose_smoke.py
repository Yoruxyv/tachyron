# Copyright (c) 2026 Hans Valerie
"""Exercise the published standalone Compose stack with disposable synthetic data."""

import argparse
import json
import logging
import re
import shutil
import struct
import subprocess
import zlib
from collections.abc import Generator
from contextlib import contextmanager, suppress
from hashlib import sha256
from http.client import HTTPConnection
from pathlib import Path
from time import monotonic, sleep
from typing import Any
from uuid import UUID, uuid4

COMPOSE_FILE = Path(__file__).resolve().parents[1] / "compose.yaml"
ORIGIN = "http://127.0.0.1:8000"
PIPELINE = "resize-grayscale-v1"
SIZE = (7, 5)
COLORS = ((255, 0, 50), (10, 200, 90))
logger = logging.getLogger(__name__)
READ_OUTPUTS = """
import json
import sys
from pathlib import Path
from PIL import Image

directory = Path("/var/lib/tachyron/results/operations") / sys.argv[1]
receipt = json.loads((directory / "execution.json").read_bytes())
outputs = []
for item in receipt["items"]:
    with Image.open(directory / item["outcome"]["output_name"]) as image:
        outputs.append([item["relative_path"], image.format, image.mode,
                        list(image.size), image.tobytes().hex()])
print(json.dumps({"receipt": receipt, "outputs": outputs}))
"""


def require(condition: bool, message: str) -> None:
    """Fail the smoke run when an observed invariant does not hold."""
    if not condition:
        raise RuntimeError(message)


def docker(*args: str, timeout: int = 30, source: str | None = None) -> str:
    """Run a bounded Docker command without a shell."""
    executable = shutil.which("docker")
    if executable is None:
        raise RuntimeError("Docker CLI is unavailable")
    result = subprocess.run(  # noqa: S603 -- Fixed Docker commands and generated project names.
        [str(Path(executable).resolve()), *args],
        capture_output=True,
        encoding="utf-8",
        errors="replace",
        input=source,
        timeout=timeout,
        check=False,
    )
    require(
        result.returncode == 0, f"Docker {args} failed\n{result.stdout}{result.stderr}"
    )
    return result.stdout.strip()


def request(
    path: str,
    *,
    status: int = 200,
    body: bytes | None = None,
    headers: dict[str, str] | None = None,
    authorized: bool = True,
) -> bytes:
    """Send loopback HTTP to the published dashboard, with the browser origin."""
    request_headers = {"Origin": ORIGIN, "Sec-Fetch-Site": "same-origin"}
    if authorized:
        request_headers["X-Tachyron-Request"] = "1"
    request_headers.update(headers or {})
    method = "GET" if body is None else "POST"
    connection = HTTPConnection("127.0.0.1", 8000, timeout=10)
    try:
        connection.request(method, path, body, request_headers)
        response = connection.getresponse()
        payload = response.read()
        require(
            response.status == status,
            f"{method} {path} returned {response.status}, expected {status}: {payload[:512]!r}",
        )
        return payload
    finally:
        connection.close()


def verify_gateway() -> None:
    """Check the built dashboard, its compiled JS and its same-origin API."""
    asset = re.search(rb'<script\b[^>]*\bsrc="(/assets/[^"]+\.js)"', request("/"))
    if asset is None:
        raise RuntimeError(
            "The dashboard did not reference a compiled JavaScript asset"
        )
    require(bool(request(asset[1].decode("ascii"))), "The dashboard asset was empty")
    require(
        b"react-dom" in request("/notices/bundled-js.md")
        and b"Tailwind Labs, Inc." in request("/notices/tailwindcss.txt")
        and b"Sindre Sorhus" in request("/notices/modern-normalize.txt")
        and b"SIL OPEN FONT LICENSE" in request("/notices/Inter-OFL.txt"),
        "The dashboard did not serve its production notices",
    )
    request("/notices/missing.txt", status=404)
    require(json.loads(request("/health")) == {"status": "ok"}, "API health mismatch")
    denied = request("/api/operations", status=403, authorized=False)
    require(
        json.loads(denied) == {"detail": "request_forbidden"},
        "The proxied request guard did not report the expected refusal",
    )


def png(rgb: tuple[int, int, int]) -> bytes:
    """Encode a deterministic opaque 2x2 fixture using only the standard library."""

    def chunk(kind: bytes, data: bytes) -> bytes:
        return (
            struct.pack(">I", len(data))
            + kind
            + data
            + struct.pack(">I", zlib.crc32(kind + data))
        )

    return (
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", struct.pack(">IIBBBBB", 2, 2, 8, 2, 0, 0, 0))
        + chunk(b"IDAT", zlib.compress((b"\0" + bytes(rgb) * 2) * 2))
        + chunk(b"IEND", b"")
    )


def api(path: str, *, data: dict[str, Any] | None = None, status: int = 200) -> Any:
    """Call a JSON endpoint through the same dashboard origin."""
    if data is None:
        return json.loads(request(path, status=status))
    headers = {"Content-Type": "application/json", "Idempotency-Key": str(uuid4())}
    return json.loads(
        request(path, status=status, body=json.dumps(data).encode(), headers=headers)
    )


def import_dataset() -> dict[str, Any]:
    """Upload the two fixtures through the public multipart import contract."""
    inputs = [png(rgb) for rgb in COLORS]
    files: list[dict[str, str | int]] = [
        {
            "part": f"file-{index}",
            "relative_path": f"{index}.png",
            "size_bytes": len(content),
            "sha256": sha256(content).hexdigest(),
        }
        for index, content in enumerate(inputs)
    ]
    metadata = json.dumps(
        {
            "schema_version": 1,
            "display_name": "Compose smoke fixtures",
            "selection": {"mode": "whole-folder", "excluded_count": 0},
            "files": files,
        }
    ).encode()
    boundary = f"tachyron-{uuid4().hex}"
    prefix = f"--{boundary}\r\nContent-Disposition: form-data; name=".encode()
    body = prefix + b'"metadata"\r\n\r\n' + metadata + b"\r\n"
    for index, content in enumerate(inputs):
        disposition = f'"file-{index}"; filename="{index}.png"\r\n'.encode()
        body += (
            prefix
            + disposition
            + b"Content-Type: image/png\r\n\r\n"
            + content
            + b"\r\n"
        )
    receipt = json.loads(
        request(
            "/api/dataset-imports",
            status=201,
            body=body + f"--{boundary}--\r\n".encode(),
            headers={
                "Content-Type": f"multipart/form-data; boundary={boundary}",
                "Idempotency-Key": str(uuid4()),
                "X-Tachyron-Metadata-SHA256": sha256(metadata).hexdigest(),
            },
        )
    )
    require(receipt["state"] == "READY", "Import did not complete")
    dataset = receipt["dataset"]
    require(
        dataset["input_count"] == len(inputs)
        and dataset["total_bytes"] == sum(map(len, inputs))
        and dataset["source"] == "import"
        and dataset["error_code"] is None,
        "Imported dataset metadata did not match the fixtures",
    )
    return dataset


def completed(path: str) -> dict[str, Any]:
    """Poll a real workload until it succeeds or reaches a bounded failure."""
    deadline = monotonic() + 40
    while monotonic() < deadline:
        observation = api(path)
        state = observation["state"]
        if state == "COMPLETED":
            return observation
        if state not in {"QUEUED", "RUNNING"}:
            raise RuntimeError(
                f"{path} ended in {state}: {observation.get('error_code')}"
            )
        sleep(0.2)
    raise RuntimeError(f"Timed out waiting for {path}")


def expected_pixels() -> list[bytes]:
    """Compute grayscale output independently from the known uniform RGB values."""
    return [
        bytes([(19595 * r + 38470 * g + 7471 * b + 32768) >> 16]) * (SIZE[0] * SIZE[1])
        for r, g, b in COLORS
    ]


def benchmark(workload: dict[str, Any], pixels: list[bytes]) -> dict[str, Any]:
    """Run direct and spawned comparison batches and verify their decoded digests."""
    options: dict[str, Any] = {
        "tiny": True,
        "repetitions": 1,
        "worker_counts": [1],
        "include_sequential": True,
    }
    run = api("/api/jobs", data={**workload, **options}, status=202)
    run_id = str(UUID(run["id"]))
    job = completed(f"/api/jobs/{run_id}")
    require(
        (
            job["completed_batches"],
            job["succeeded_images"],
            job["failed_images"],
            job["unknown_batches"],
        )
        == (4, 8, 0, 0),
        "Benchmark terminal accounting mismatch",
    )
    history = api(f"/api/benchmarks/{run_id}")
    experiment = history["result"]["experiment"]
    records = experiment["records"]
    require(
        experiment["context"]["pipeline"] == PIPELINE
        and len(records) == 4
        and {row["step"]["workers"] for row in records} == {0, 1},
        "Benchmark operation or schedule mismatch",
    )
    digest = sha256(
        "".join(sha256(image).hexdigest() for image in pixels).encode()
    ).hexdigest()
    for row in records:
        require(
            row["parity"]
            == {
                "verified": 2,
                "issues": [],
                "unexpected_output": False,
                "pixels_sha256": digest,
            },
            "Benchmark decoded output did not match the independent reference",
        )
    logger.info("Benchmark %s verified 8 decoded outputs (%s)", run_id, digest)
    return history


def manual(
    workload: dict[str, Any], pixels: list[bytes], compose: tuple[str, ...]
) -> tuple[str, dict[str, Any]]:
    """Run a spawned Manual workload and examine its actual published PNGs."""
    admitted = api(
        "/api/operations", data={**workload, "mode": "manual", "workers": 1}, status=202
    )
    run_id = str(UUID(admitted["run_id"]))
    snapshot = completed(f"/api/operations/{run_id}")
    require(
        snapshot["operation"] == PIPELINE
        and snapshot["progress"]
        == {
            "total": 2,
            "succeeded": 2,
            "failed": 0,
            "unknown": 0,
            "not_started": 0,
            "pending": 0,
        },
        "Manual terminal accounting mismatch",
    )
    outputs = read_manual(compose, run_id)
    require(
        outputs["receipt"]["state"] == "COMPLETED"
        and outputs["outputs"]
        == [
            [f"{index}.png", "PNG", "L", list(SIZE), image.hex()]
            for index, image in enumerate(pixels)
        ],
        "Manual published PNGs did not match the independent reference",
    )
    logger.info("Manual %s verified two %sx%s mode L PNGs", run_id, *SIZE)
    return run_id, outputs


def read_manual(compose: tuple[str, ...], run_id: str) -> dict[str, Any]:
    """Decode owned output files with the installed Pillow PNG reader."""
    return json.loads(
        docker(
            *compose,
            "exec",
            "-T",
            "backend",
            "python",
            "-",
            run_id,
            source=READ_OUTPUTS,
        )
    )


@contextmanager
def timed(name: str, measurements: dict[str, float]) -> Generator[None]:
    """Record elapsed wall time even when a phase fails."""
    started = monotonic()
    logger.info("Starting %s", name)
    try:
        yield
    finally:
        measurements[name] = round(monotonic() - started, 2)
        logger.info("%s took %.2fs", name, measurements[name])


def state_volume(compose: tuple[str, ...]) -> dict[str, Any]:
    """Read the mount used by the backend's dataset and result stores."""
    backend = docker(*compose, "ps", "--quiet", "backend")
    mounts = json.loads(docker("inspect", "--format", "{{json .Mounts}}", backend))
    return next(
        mount for mount in mounts if mount["Destination"] == "/var/lib/tachyron"
    )


def smoke(
    compose: tuple[str, ...], evidence: dict[str, Any], timings: dict[str, float]
) -> None:
    """Build, exercise and recreate the standalone stack."""
    with timed("image build", timings):
        docker(*compose, "config", "--quiet")
        docker(*compose, "build", "--pull", timeout=480)
    with timed("readiness", timings):
        docker(
            *compose,
            "up",
            "--no-build",
            "--detach",
            "--wait",
            "--wait-timeout",
            "50",
            timeout=70,
        )
        verify_gateway()
    before = docker(*compose, "ps", "--quiet").splitlines()
    require(len(before) == 2, "Expected two Compose services")
    volume = state_volume(compose)
    require(volume["Type"] == "volume", "The state mount is not a named volume")
    evidence["state_volume"] = volume["Name"]
    with timed("import and workloads", timings):
        dataset = import_dataset()
        require(dataset in api("/api/datasets"), "Dataset was not listed")
        evidence["dataset"] = dataset
        workload: dict[str, Any] = {
            "dataset_id": dataset["dataset_id"],
            "operation": PIPELINE,
            "width": SIZE[0],
            "height": SIZE[1],
        }
        pixels = expected_pixels()
        history = benchmark(workload, pixels)
        evidence["benchmark"] = history
        run_id, outputs = manual(workload, pixels, compose)
        evidence["manual"] = outputs
    with timed("recreation and persistence", timings):
        docker(
            *compose,
            "up",
            "--no-build",
            "--force-recreate",
            "--detach",
            "--wait",
            "--wait-timeout",
            "50",
            timeout=90,
        )
        after = docker(*compose, "ps", "--quiet").splitlines()
        require(
            len(after) == 2 and not set(before).intersection(after),
            "Services were not recreated",
        )
        evidence["containers"] = {"before": before, "after": after}
        require(state_volume(compose) == volume, "The state volume mount changed")
        verify_gateway()
        require(dataset in api("/api/datasets"), "Dataset metadata was lost")
        job_id = history["job"]["id"]
        require(history == api(f"/api/benchmarks/{job_id}"), "History changed")
        require(
            outputs == read_manual(compose, run_id), "Manual output or receipt changed"
        )
        logger.info(
            "Recreated both services and verified retained dataset, history and PNGs"
        )


def diagnostics(compose: tuple[str, ...], directory: Path) -> None:
    """Collect synthetic-project diagnostics without masking the test failure."""
    for name, args in (
        ("status", ("ps", "--all")),
        ("containers", ("logs", "--no-color", "--tail", "100")),
    ):
        with suppress(OSError, RuntimeError, subprocess.TimeoutExpired):
            (directory / f"{name}.log").write_text(
                docker(*compose, *args), encoding="utf-8"
            )


def clean(compose: tuple[str, ...], project: str, directory: Path) -> None:
    """Remove the generated project and check that its owned resources are gone."""
    docker(
        *compose, "down", "--volumes", "--rmi", "local", "--timeout", "20", timeout=55
    )
    label = f"label=com.docker.compose.project={project}"
    for resource in ("container", "network", "volume"):
        require(
            not docker(
                resource,
                "ls",
                "--quiet",
                "--filter",
                label,
                *(("--all",) if resource == "container" else ()),
            ),
            f"Cleanup left a labeled {resource}",
        )
    (directory / "cleanup.txt").write_text(
        "No labeled containers, networks or volumes\n", encoding="utf-8"
    )
    logger.info("Cleaned disposable project %s", project)


def run(directory: Path) -> None:
    """Own a fresh Compose namespace and retain evidence for success or failure."""
    directory.mkdir(parents=True)
    project = f"tachyron-smoke-{uuid4().hex}"
    compose = ("compose", "-f", str(COMPOSE_FILE), "-p", project)
    (directory / "project.txt").write_text(f"{project}\n", encoding="utf-8")
    timings: dict[str, float] = {}
    evidence: dict[str, Any] = {"project": project, "seconds": timings}
    verified = False
    try:
        evidence["docker"] = docker(
            "version", "--format", "{{.Server.Version}} {{.Server.Os}}/{{.Server.Arch}}"
        )
        evidence["compose"] = docker("compose", "version", "--short")
        smoke(compose, evidence, timings)
        verified = True
    finally:
        if not verified:
            diagnostics(compose, directory)
        try:
            with timed("cleanup", timings):
                clean(compose, project, directory)
        finally:
            (directory / "evidence.json").write_text(
                json.dumps(evidence, indent=2) + "\n", encoding="utf-8"
            )


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "evidence_dir",
        type=Path,
        help="New directory for diagnostic and smoke evidence",
    )
    run(parser.parse_args().evidence_dir)
