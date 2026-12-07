# Local Docker Compose deployment

This optional deployment runs the built dashboard and one API process on a single
machine. Use Docker Engine 28 or newer with the Compose plugin and Linux
containers. On Windows and macOS, select the Linux engine in Docker Desktop.
[Docker’s loopback publishing behavior](https://docs.docker.com/engine/network/port-publishing/)
and the [tested host configurations](deployment-acceptance.md#hosts-and-filesystems)
describe the network and platform boundaries.

## Start and use

From the repository root, follow the
[preflight environment setup](deployment-preflight.md#match-the-startup-command-to-the-preflight)
to clear conflicting Compose controls. Run the standalone preflight, then review
its output before starting the exact Compose project it checked.

```sh
python -m scripts.compose_preflight
```

```sh
docker compose --project-directory . -p tachyron -f compose.yaml up --build --detach --wait
```

If you use the checkout's `.env`, pass `--env-file .env` to both commands.
For another interpolation file or project name, pass the same file or matching
project flags to both commands.

Open [the dashboard](http://127.0.0.1:8000). This exact address is on the API’s
existing browser Origin allowlist. Port 8000 must be free, so stop a native
Tachyron API using that port before starting Compose.

Nginx serves the compiled dashboard and proxies `/health` and `/api/` on the same
origin. Compose publishes only the dashboard port on IPv4 loopback. The backend
runs on an internal Compose network. The proxy forwards the browser’s Host,
Origin and request headers to the existing
[local request checks](api.md#local-request-boundary). This is a trusted
single-operator deployment. Keep the port bound to loopback.

The images build from the existing `apps/server/uv.lock` and
`apps/web/package-lock.json`, with digest-pinned base images. Dependencies
are installed during the build. Both containers run as non-root users with
read-only root filesystems, with writable temporary directories where needed.
The dashboard health check requests its static page and the API’s liveness
endpoint through the proxy. Liveness alone does not establish worker capacity.

## Run a workload

1. In **Experiments**, use **Import folder** to register PNG or JPEG files.
2. Choose **Manual** and start with one or two workers. The **Live Worker
   Monitor** shows observed worker instances and acknowledged outcomes.
3. Choose **Adaptive** and check the recorded decision. The default policy needs
   at least 576 images for calibration trials. A smaller workload can run with
   the fallback configuration. [Calibration budgets](adaptive-execution.md#preflight-and-progressive-budgets)
4. For a quick **Benchmark**, enable **Tiny functional test**, use one measured
   repetition, and choose direct sequential execution with 1 and 2 pool workers
   in the custom comparison. Review output parity and the saved benchmark.

The tiny comparison checks the workflow. Use the
[benchmark methodology](benchmarking.md) for a performance study.

## Run the Compose smoke check

With port 8000 free, run this from the repository root with Python 3.11 or newer.
Give the script a new evidence directory outside the checkout.

```sh
python scripts/compose_smoke.py /path/to/new-compose-smoke-evidence
```

The script builds the production images, uploads two synthetic PNGs via the
dashboard origin, and runs a tiny grayscale Benchmark and Manual job. It checks
decoded pixels, recreates both containers, and verifies that the original state
volume still serves the dataset, history and Manual outputs. It cleans up its
generated Compose project and writes phase durations and verification evidence to
the supplied directory. Service status and logs are saved on failure. The
separate **Standalone Compose Smoke** GitHub Actions job runs the same script and
retains failure artifacts.

## Data and shutdown

The Compose project owns the `state` named volume at `/var/lib/tachyron`
inside the backend. It contains the managed dataset bytes and SQLite dataset
catalog in `datasets/`, and the SQLite benchmark history, output images and
execution receipts in `results/`. A new project starts with an empty catalog.

Use the local Docker volume driver. Tachyron relies on hard links for atomic
publication, private directory permissions and SQLite file locking. Published
files and their temporary files need the same filesystem. Keep these paths on
the named volume, including on Docker Desktop, where the volume uses Linux
filesystem semantics inside the VM.

```sh
docker compose stop
docker compose up --detach --wait
```

`stop` lets Uvicorn stop accepting requests and hands shutdown to the existing
API lifespan. The coordinator requests cooperative cancellation and drains
owned workers before closing storage. Compose allows up to two minutes for the
backend to stop before forced termination. Long-running tasks can exceed that
window. Inspect the retained receipts to determine what finished.

The volume survives container restart, recreation and `docker compose down`.
Keep the same Compose project name to reconnect to the same volume. Removing
the volume deletes its contents. Stop the services before backing up the volume
with your Docker tooling so the SQLite stores and their files are copied together.
Live monitor snapshots expire when the backend restarts. Use the retained
benchmark history or [persisted execution receipts](operational-telemetry.md#inspect-persisted-receipts)
to recover evidence.

To read a retained Manual or Reuse receipt, substitute its ID for `RUN_ID`:

```sh
docker compose exec backend tachyron-execute inspect /var/lib/tachyron/results/operations/RUN_ID
```

For Adaptive, use `inspect-adaptive` on the same directory.

## Resource limits and measurements

The backend defaults to a four-CPU quota and a 4 GiB memory limit. To adjust
either value, set these variables in the shell or the Compose project’s `.env`
file before starting:

```dotenv
TACHYRON_COMPOSE_CPUS=4
TACHYRON_COMPOSE_MEMORY=4g
```

The CPU setting limits time across the container’s processes. It does not
pin cores. Adaptive and custom benchmark admission use the resource constraints
visible to Tachyron. Large images or explicit manual configurations can still
exhaust memory. Start with small worker counts, and check Docker Desktop’s
VM limits and available disk space along with the service limits.

Report Docker and Python versions, CPU and memory limits, the host or VM, the
storage configuration and the tested commit with benchmark measurements. CPU
utilization and RSS sample the processing process tree. Docker accounting can
include other activity and memory such as filesystem cache. Native and container
runs have separate provenance and can differ because of quota, VM and storage
overhead. The cooperative benchmark lock is local to the container’s temporary
filesystem, so avoid running native or other container workloads concurrently
when collecting measurements.

## Troubleshooting

Run these commands from the repository root to see which service is ready and
read its startup logs.

```sh
docker compose ps
docker compose logs backend dashboard
```

- If port 8000 is already in use, stop the native API or the other local service
  using the port, then restart Compose.
- If protected browser requests return `403`, open the dashboard at
  [http://127.0.0.1:8000](http://127.0.0.1:8000) so its origin matches the API
  allowlist.
- For storage permission or hard-link errors, check that the backend uses the
  local named volume described in [Data and shutdown](#data-and-shutdown).
