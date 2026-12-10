# Durable batch capacity calibration

The raw durable batch coordinator can report a capacity advisory for the workers
the operator has already enrolled. Enable `--capacity-calibration` on a fresh
`distributed-coordinator` run. Use the existing worker caps, allowlist, and
Cassandra selection. Each authenticated worker still advertises one slot.

## Prepare disjoint cohorts

Place distinct inputs under `calibration/small/`, `calibration/large/`,
`evaluation/small/`, and `evaluation/large/` as applicable. The operator defines
the two workload classes and should choose comparable format, dimensions,
decode complexity, and pipeline settings in each cohort. Use at least one class,
and use the same classes in both cohorts. Each file has a distinct content
digest across the combined dataset.

The ordinary FIFO order places the calibration cohort first. The coordinator
freezes its forecast when it admits the first evaluation claim, using only
eligible calibration samples already completed at that point. The remaining
evaluation files measure the estimate. The coordinator can have earlier work
in flight and accounts for that work in the forecast. It keeps dispatching
under the existing capacity rules throughout both cohorts.

Plan for at least three completed samples per class per participating worker.
With unequal worker speeds, provide extra calibration inputs because the
scheduler assigns work as slots become available. The advisory window has a
90-second budget from the first claim, a maximum of 64 inputs in each cohort,
and four retained samples per class per worker.

## Read the advisory

The normal path-to-outcome JSON remains on stdout. A run with calibration
enabled writes one versioned `capacity_calibration` JSON record to stderr
after the listener closes. A measured record includes the frozen prediction,
actual evaluation time, and absolute error in seconds. Times start at the first
evaluation claim and end at the last verified evaluation exposure. Input
staging and listener startup are outside this interval. The record includes
the logical roster, runtime, transform, manifest digest, sample counts, and
coordinator observation scope. Treat it as historical evidence for that run.

A completion contributes only after the accepted claim's authoritative ledger
update and verified result exposure. Recovered results and repeated receipts
provide no samples. An incomplete cohort, stale or missing worker, incarnation
change, resource limit, retry, failed attempt, or expired observation window
withdraws the estimate and records a fallback reason. Resumed batches retain
the existing operator policy and report `resumed_batch`. Every fallback leaves
the admitted workload and configured resources under the ordinary batch rules.

Use matched workload evidence and hardware-specific resource measurements when
deciding whether an operator-selected roster is worthwhile. A CPU-cap experiment
on one host measures capacity differences under that host's storage and network
conditions. Separate physical hosts and other workloads require their own
evaluation. Calibration leaves enrollment, resource caps, and Cassandra
topology under operator control.
