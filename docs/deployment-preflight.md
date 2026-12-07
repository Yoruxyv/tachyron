# Deployment preflight

Run with Python 3.11 or newer from the Tachyron checkout. Use a local Docker
context, Docker Engine 28 or newer in Linux mode, and the Docker Compose v2 or
newer plugin. Batch and stream require a Linux x86-64 engine. Compose parses the
selected overlays during preflight, including their `!override` tags.

```sh
python -m scripts.compose_preflight
python -m scripts.compose_preflight --mode batch --project tachyron-batch-a
python -m scripts.compose_preflight --mode stream --project tachyron-stream-a --observability --topology
```

Use `--project` to match your intended Compose `-p` value. Standalone defaults
to `tachyron`. Use separate project names for each deployment and mode.
Supply the existing mode-specific shell variables or pass `--env-file` with a
private Compose interpolation file. Shell values take precedence. The checkout's
`.env` is used by default if present. Use the same variables, project, files and
profiles for startup. Preflight takes project, file and profile selection from
its own flags and ignores ambient `COMPOSE_*` controls.

| Selection         | Compose files and profiles                                                                                                                                                                                                                             | Host listener    |
| ----------------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------ | ---------------- |
| Standalone        | `compose.yaml`, no profile. [Docker setup](docker.md)                                                                                                                                                                                                  | `127.0.0.1:8000` |
| Batch             | `compose.distributed.yaml`, `distributed`. `--storage-fourth` adds `storage-fourth` for partition demonstrations. [Batch setup](distributed-batch.md#start-a-batch)                                                                                    | None             |
| Stream            | `compose.stream.yaml`, `stream`. The `stream-tools` producer and operator are one-off commands. Preflight inspects the producer mount for its password and excludes the one-offs from startup totals. [Stream setup](distributed-stream.md#deployment) | None             |
| `--observability` | Distributed only. Adds `compose.observability.<mode>.yaml` and the dashboard to the selected base profile. [Observer configuration](distributed-observability.md#enable-the-workspace)                                                                 | `127.0.0.1:8000` |
| `--topology`      | Requires `--observability`. Adds `compose.topology.<mode>.yaml`. [Topology setup](distributed-topology.md#operator-setup)                                                                                                                              | Same dashboard   |

Keep private files and absolute bind sources on the local host. Give the intended
container identities read and traverse access. Preflight checks what the invoking
host account can read. The Docker Desktop file-sharing and Linux UID 10001
perspectives require verification in the running deployment.

## Outcomes

| Output                     | Meaning                                                                                  |
| -------------------------- | ---------------------------------------------------------------------------------------- |
| `PASS preflight`, exit 0   | The observed prerequisites support a fresh startup attempt.                              |
| `BLOCKER`, exit 1          | A prerequisite failed or a mandatory check was inconclusive.                             |
| `WARNING` or `UNKNOWN`     | Review advisory findings, such as capacity, or observations that require runtime access. |
| `BLOCKER usage`, exit 2    | Correct the arguments using `--help`.                                                    |
| `BLOCKER interrupted`, 130 | The operator interrupted preflight.                                                      |

- **Docker or Compose.** Check that the local Linux engine is running, select
  its local socket or Desktop named pipe, and check engine and plugin versions.
  Clear endpoint and TLS overrides for this check. If Compose rejects the model,
  verify required interpolation variables and the selected overlay spelling.
  The check keeps Compose diagnostics and the rendered model private.
- **Project or port.** Review all resources for the selected project, including
  stopped containers and retained volumes. Matching checkout and Compose file
  labels are evidence of an existing deployment and block a fresh start. A
  resource name alone leaves ownership unverified. A dashboard publication and
  an unavailable port can coincide without proving which process holds the
  port. Recheck the port and project immediately before a startup decision.
- **Private configuration.** Check the stable batch UUID, referenced bind
  sources, TLS CA, leaf and key for each service, worker pins and target SAN.
  The TLS check exchanges handshakes in memory. For observability, check the
  configured mount paths, workload, operator token and scoped producer inputs.
  For stream, verify the NATS authorization include and account grants through
  the documented broker checks. The host check reads the include and verifies
  separate password files. Keep private values out of shared output.
- **Resources.** Three Cassandra services each declare 1750 MiB and a 1.5 CPU
  quota. Batch can add a fourth with the same limits. Totals are configured
  caps, CPU quotas do not reserve cores, and some services are uncapped.
  Compare with the engine's CPU and total memory and check real headroom on the
  engine host. Checkout filesystem free space can differ from Docker data disk
  free space, especially on Docker Desktop.

## Readiness after startup

Keep these observations distinct when deciding whether to submit work.

| Observation                       | Where to verify                                                                                                                                                                                                       |
| --------------------------------- | --------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| Expected roles and Docker state   | Selected Compose model and project containers.                                                                                                                                                                        |
| Reachability and process health   | Loopback dashboard, API `/health` and Compose probes. Cassandra's binary listener and the NATS TCP probe establish reachability.                                                                                      |
| API authorization                 | [Local request policy](api.md#local-request-boundary) and the [distributed bearer token](distributed-observability.md#enable-the-workspace). The browser keeps the token in memory.                                   |
| Dependencies and workload state   | [Distributed diagnostics](distributed-observability.md#version-1-http-contract) for the current deployment and observer. Check Cassandra, JetStream and workload observations as applicable.                          |
| Worker sessions and participation | [Infrastructure topology](distributed-topology.md#reading-the-dashboard) and current authenticated worker and workload observations. A network attachment, identity or health probe does not establish participation. |

Treat missing, stale or mismatched topology and runtime observations as unknown.
Use the existing authenticated Distributed diagnostics and Infrastructure views
for operator-facing readiness. Cluster controls act on workloads. Docker
lifecycle and provisioning stay with the trusted host operator.
