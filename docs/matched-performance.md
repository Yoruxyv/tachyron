# Matched performance evidence

The distributed workspace can load a historical performance study through the
existing authenticated operator API. Install the bounded `matched-performance.json`
in the same private, read-only directory as the Docker topology capture. The
dashboard loads the comparison on demand. Routine summary polling skips the
study. The optional `matched_performance` field in the full evidence export
preserves raw marks and the trial artifact digests for independent recomputation.

## Study contract

Use version `1`, the exact processing `revision`, a `host` label, experimental
`conditions`, and the pipeline `resize-grayscale-v1-256x256-lanczos-png`. Set
`cold_storage_ready_ns` only when the operator timed a separate storage startup.
Each of up to two `datasets` records the ordered `input_sha256`, expected
`decoded_sha256`, compressed `input_bytes`, image count `items`, and `trials`.
Input and pixel-set digests identify ordered sequences in the measurement
protocol. Publish the fixture manifests and trial derivations privately.

A trial records `mode` (`sequential`, `local1`, `local2`, `distributed1` or
`distributed2`), `block`, `boundary`, `started_ns`, `finished_ns`, `outputs`,
`decoded_sha256`, and the raw trial artifact `reference_sha256`. Block `0` is
the warm-up. Remaining blocks are measured paired repetitions. Start and finish
are marks on the same operator clock for that trial. The optional `roster_ns`
marks the observation before result downloads. `startup_ns` is separately
measured time to a ready per-run target. `execution_ns` describes the local
engine's parent clock or the distributed scheduler's release-to-terminal
clock. Keep those phases scoped to their mode. `participants` is the count of
observed workers that performed tasks when coverage supports it. An absent
measure stays null. Per-node and worker resource readings, RPC, transfer and
queue observations remain in their separate scoped panels and raw exports.

Allowed primary boundaries are `received_outputs` from a request with ready
inputs to all client-received result bytes, `local_publication` from local
manifest construction to prepared outputs, and `http_terminal_roster` from HTTP
submission to an observed terminal roster. A shared client boundary includes
the real costs of each interface. Document the host, readiness conditions, and
output retrieval path. Preserve process startup even when a warmed service
starts new workers for each measured trial.

## Recompute

1. Hash every input and verify every decoded PNG against the independently
   retained expected output. Match the raw trial files to `reference_sha256`.
2. Exclude the warm-up from statistics. A measured trial qualifies when the
   clock advances, the full image count is present, and the ordered decoded
   output digest matches the cohort. Report unqualified trials as censored.
3. Subtract each trial's start from finish. Recompute mean, median, sample
   standard deviation, and unique outputs divided by summed elapsed time.
   Nearest-rank p50, p95 and p99 require 1, 20 and 100 observations respectively.
4. Intersect verified non-warm-up block IDs for each shared-boundary comparison.
   Require a verified warm-up in both modes and at least five matched blocks.
   Divide the baseline mean by the candidate mean on those exact blocks.
   Compute the median candidate-minus-baseline duration from paired trials.
   To compare two local baselines, use the common blocks for both and the
   candidate, then select the local pool with the lower mean on those blocks.

One machine and workload cohort supports only its declared comparison.
Historical truth and independent result verification stay separate from the
current worker, broker, ring and recovery windows.
