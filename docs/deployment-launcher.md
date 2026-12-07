# Start a fresh Compose deployment

The launcher prepares private configuration and starts a fresh local Tachyron
project. Run it from the checkout with the supported local Docker context
selected. Use the [deployment preflight guide](deployment-preflight.md) for
platform requirements, resource limits, and an independent read-only check.

## Choose a deployment

| Mode       | Supported selections                                                | Workload control                                                                     |
| ---------- | ------------------------------------------------------------------- | ------------------------------------------------------------------------------------ |
| Standalone | Default mode, optional explicit project and `--env-file`            | Local dashboard                                                                      |
| Batch      | Observability enabled, optional `--topology` and `--storage-fourth` | Distributed dashboard starts or resumes the configured batch                         |
| Stream     | Observability enabled, optional `--topology`                        | Distributed dashboard starts or pauses the consumer and publishes the approved input |

Raw distributed execution remains available through the
[batch](distributed-batch.md#start-a-batch) and [stream](distributed-stream.md#deployment)
Compose entry points. The launcher starts the dashboard-enabled profiles and
leaves all workload actions to the operator.

### Standalone

The default project is `tachyron`. Standalone requires only Python, Docker and
Compose on the host. The launcher uses the checkout's `.env` when present,
or the file explicitly selected with `--env-file`.

```sh
python -m scripts.compose_launch start
```

### Batch and stream

Use an owner-controlled parent directory outside the checkout and choose a new
child directory for each deployment. The distributed command uses
`cryptography` from the existing locked development environment. On Linux,
install your OS's `setfacl` utility if the host user differs from container UID 10001. On Windows the command uses Windows PowerShell and the native filesystem
access-control API.

For batch, pass the dataset directory. Ensure container UID 10001 can read the
dataset and traverse its directories. The launcher uses the dataset in place.
Choose separate dataset and private configuration directories. Neither may
contain the other after resolving filesystem aliases. Startup checks the
effective dataset mount even for a previously prepared bundle.
For stream, pass a single image of at most 1 MiB. Preparation copies it into
the producer's private directory and exposes it to the dashboard as `input`.

```powershell
$private = 'C:/private/tachyron/batch-a'
uv run --locked --project apps/server --extra dev python -m scripts.compose_launch prepare --mode batch --project batch-a --config-dir $private --input C:/data/images --topology
uv run --locked --project apps/server --extra dev python -m scripts.compose_launch start --mode batch --project batch-a --config-dir $private --topology
```

```powershell
$private = 'C:/private/tachyron/stream-a'
uv run --locked --project apps/server --extra dev python -m scripts.compose_launch prepare --mode stream --project stream-a --config-dir $private --input C:/data/fixture.png
uv run --locked --project apps/server --extra dev python -m scripts.compose_launch start --mode stream --project stream-a --config-dir $private
```

Use the same mode, project, and overlay flags for preparation and startup.
Preparation writes `compose.env` plus a completion marker in the private
directory. Existing directories, incomplete preparation, and mismatched
selections are refused. Keep the original settings and volumes for operator-led
recovery. Startup only accepts fresh Compose projects.

## Credentials and permissions

Preparation generates a private certificate authority and separate
coordinator and worker credentials. It discards the CA signing key after
issuing the leaves. The coordinator's DNS identity matches the selected mode.
Worker leaf pins are stored in the coordinator's private allowlist. Startup
checks the encoded public-key identities as well as the certificate matching
and mutual trust checks already in preflight. Generated leaves are valid for
90 days. Preparation and startup never rotate existing credentials.

The dashboard operator token is written to `operator.token` in the private
directory. Read it locally and paste it into the Distributed workspace. The
dashboard keeps this value in memory. For stream, broker credentials are
separate from the dashboard token and scope each identity to its own reply
inbox and the broker subjects it needs.

Windows preparation applies an owner-only ACL before creating credentials.
Linux preparation restricts the bundle root to the owner and grants UID 10001
read or traverse access to the generated bind sources it needs. Keep the
parent directory under operator control. The Compose daemon and local
administrator are trusted operators. On startup, the launcher verifies
required mounts in the running containers. Docker Desktop file sharing,
filesystem ACL support, and user namespace mappings can affect access.

## Interpret startup

- **Prepared** means the private configuration exists for the requested
  deployment. A prepare command creates no containers.
- **Preflight** means the Compose selection and fresh-start prerequisites
  passed. The launcher uses the same interpolation and verified context for the
  startup command. Project and port observations are point-in-time.
- **Containers and dashboard health** mean Compose confirmed its startup
  conditions and `/health` responded at `127.0.0.1:8000`.
- **Operator access** confirms the API refused a request without the capability
  and accepted the mounted token. The host launcher sends no bearer token to a
  potentially unrelated listener.
- **Runtime readiness** is observed in Distributed diagnostics and
  Infrastructure. Check dependency availability, authenticated worker sessions,
  participation after an explicit workload start, and verified committed
  results there.

For project or port conflicts, inspect the existing resources before choosing
another project or startup time. For failed UID access, check the selected
bind paths, container UID, and Docker Desktop file sharing. For an incomplete
startup, inspect the exact Compose project's containers and service logs.
Timeouts and interrupts can leave partial resources. Keep them for inspection
and use the appropriate operator recovery command. If Docker reports exhausted
network address pools, review the daemon's network capacity with its operator.
An empty launcher lock can remain after a forced process exit. Check for an
active launcher before clearing the stale lock in your temporary directory.
Avoid concurrent manual Compose operations on the selected project. The launcher
lock coordinates launcher invocations under the current user.
