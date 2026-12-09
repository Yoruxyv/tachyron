# Distributed RGB processing

The raw distributed batch and stream profiles can opt into one
`resize-rgb-v1` operation at 256 × 256. Workers normalize the input to 8-bit
RGB, resize with Lanczos and commit one lossless RGB PNG per task. The
stock profiles and managed dashboard use `resize-grayscale-v1` by default.

## Select RGB for a fresh project

Follow the [raw batch setup](distributed-batch.md#start-a-batch) or
[raw stream setup](distributed-stream.md#deployment) to prepare private
credentials and input files. Use a new, operator-owned project and fresh
state. Use the same project, environment and file selection for every command.

| Workload | Compose files in order                               | Profiles                                                                 |
| -------- | ---------------------------------------------------- | ------------------------------------------------------------------------ |
| Batch    | `compose.distributed.yaml`, `compose.rgb.batch.yaml` | `distributed`                                                            |
| Stream   | `compose.stream.yaml`, `compose.rgb.stream.yaml`     | `stream`, with `stream-tools` for one-off producer and operator commands |

For example, the raw batch Compose prefix is:

```sh
docker compose -p "$project" --env-file "$settings" \
  -f compose.distributed.yaml -f compose.rgb.batch.yaml --profile distributed
```

Use that prefix for build, startup, inspection and scoped shutdown. The stream
overlay selects the same pipeline for the consumer, both workers, the producer
and the operator. Use it for staged replay and retained inspection as well as
startup. Keep the raw ingress and storage on their existing private networks.
The [preflight](deployment-preflight.md) continues to check the base
selection and its settings. Render the full two-file Compose command with
`config --quiet` before starting the optional overlay.

## Runtime, state and evidence

The v1 worker wire format is unchanged. Registration requires the exact
`resize-rgb-v1/pillow-<version>` runtime for the RGB listener. A grayscale
worker or a different Pillow runtime is refused before claiming work.
Grayscale deployments keep the same `resize-grayscale-v1/pillow-<version>`
fingerprint and accept matching legacy workers.

A durable batch seal binds the pipeline through that runtime fingerprint.
A stream event stores the pipeline in its versioned header and logical key.
Replay preserves those fields and the staged bytes. A different pipeline
cannot resume the batch, reuse the stream state or reinterpret a retained event
as an RGB result. A mismatched stream event remains unacknowledged and
ineligible for pruning as a completed result. Preserve the original
deployment selection to recover an existing workload.

RGB uses the existing 256 KiB transfer frames and size limits, with a
263,169-byte bound for a 256 × 256 RGB PNG. The coordinator validates the
encoded size, committed digest, PNG mode, and dimensions. To verify a
downloaded output, compare the committed bytes first and then independently
decode its RGB pixels. For raw batch evidence, record the seal runtime and
Cassandra terminal row. For stream, record the event pipeline, staged
identity, broker sequence and authoritative committed result. The original
grayscale event encoding and evidence interpretation are unchanged.
