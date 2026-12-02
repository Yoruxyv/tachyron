# Tachyron R5 cross-device validation

**Report date · 2 December 2026**

Five Windows devices each submitted one completed session of the same 96-image benchmark. All recorded batches agreed on the decoded-output hash. Four workers improved mean batch time relative to direct sequential execution on all five devices. Eight workers had the lowest observed mean on three devices and increased sampled peak memory on all five.

## 1. Experimental method

See the [v3 benchmark specification](../../benchmarking.md#sequential-comparison-v3) for the timing boundary and output verification contract.

The study compared direct sequential execution and pools of 1, 2, 4 and 8 spawned worker processes. Direct sequential execution uses the calling process and is represented by `workers=0` in the exports. Each device ran one non-tiny v3 experiment. The five configurations each had one warm-up and five measured repetitions, giving 30 successful batches per device and 150 total. Warm-ups were excluded from performance statistics. The sequential warm-up ran first to establish the output reference. Each measured round interleaved configurations in a deterministically seeded order using seed 2026.

All five exports recorded clean commit `ce877d68e0e07f73184234c423f6d30191075750` and the same loaded-source SHA-256, `572f8bdeefbeab3224a1ccba2125473e134cb0607fddc770943fa7f4f643fbd0`. The runtime versions were Tachyron 0.1.0, CPython 3.13.9, Pillow 13.0.0 and psutil 7.2.2. The input manifest froze 96 synthetic RGB JPEG and RGBA PNG files totaling 46,436,155 bytes. The benchmark used the same pipeline and input limits on each host, with 128 × 128 grayscale PNG output. Manifest SHA-256 `149885b3e171945677095e5615c128d27a9207390c6311e622cf284324190b22`.

The batch timer included validation, reads, decoding, image transformation, output writes and per-batch reporting. Pool timings also included startup and shutdown. Initial dataset discovery, benchmark export, parity verification and output-retention cleanup were outside the measured interval. CPU and memory sampling was configured for 0.1 s and overlapped the timed processing.

Throughput is the mean of successful images divided by elapsed time in each measured batch. Speedup divides each device’s sequential mean by its configuration mean. Pool efficiency divides that speedup by the requested worker count and expresses it as a percentage. Sequential efficiency is unavailable. Mean CPU is weighted by the duration covered by CPU observations in each measured batch and is expressed as process-tree utilization relative to one logical core. Sampled peak RSS is the maximum observed process-tree resident memory across measured batches. Error bars show sample standard deviation, with five measured batches per configuration.

## 2. Device specifications

All devices reported Windows 11 on x86-64. The core counts, affinity, RAM and generic CPU identifier come from `runs.json`. Exact model names and Windows build numbers come from `host.json` where supplied. Available RAM describes the capture point and can change during the run.

| Device   | Exact CPU model                      | Recorded CPU identifier                             | Physical / logical cores | Affinity-visible CPUs | Total RAM (GiB) | Available RAM at capture (GiB) | Windows build |
| -------- | ------------------------------------ | --------------------------------------------------- | -----------------------: | --------------------: | --------------: | -----------------------------: | ------------: |
| Device A | Unavailable                          | AMD64 Family 25 Model 68 Stepping 1, AuthenticAMD   |                   8 / 16 |                    16 |           15.82 |                           4.26 |   Unavailable |
| Device B | 13th Gen Intel(R) Core(TM) i5-13420H | Intel64 Family 6 Model 186 Stepping 2, GenuineIntel |                   8 / 12 |                    12 |            7.71 |                           1.93 |         26200 |
| Device C | 12th Gen Intel(R) Core(TM) i7-12700H | Intel64 Family 6 Model 154 Stepping 3, GenuineIntel |                  14 / 20 |                    20 |           15.63 |                           2.55 |         26300 |
| Device D | Unavailable                          | Intel64 Family 6 Model 198 Stepping 2, GenuineIntel |                  14 / 14 |                    14 |           31.70 |                          13.40 |   Unavailable |
| Device E | Unavailable                          | Intel64 Family 6 Model 183 Stepping 1, GenuineIntel |                  14 / 20 |                    20 |           15.63 |                           1.70 |   Unavailable |

## 3. Performance and resource use

The device labels in the figures match the hardware in this table. CPU families are shown where an exact model was unavailable. See the [full device specifications](#2-device-specifications) for the original CPU identifiers, affinity and Windows build information.

Fastest means the lowest observed average batch time among the five tested configurations. The last column shows the percent change in mean time when going from four to eight workers. Negative values indicate a reduction.

| Device   | CPU                       | Cores / threads | RAM (GiB) | Fastest observed count | Mean ± SD (s) | Throughput (images/s) | Sequential-relative speedup | 4 → 8 worker time change |
| -------- | ------------------------- | --------------: | --------: | ---------------------: | ------------: | --------------------: | --------------------------: | -----------------------: |
| Device A | AMD Family 25, Model 68   |          8 / 16 |     15.82 |                      8 | 1.121 ± 0.040 |                  85.7 |                       2.86× |                   -13.9% |
| Device B | Intel Core i5-13420H      |          8 / 12 |      7.71 |                      8 | 0.799 ± 0.033 |                 120.3 |                       2.31× |                    -3.8% |
| Device C | Intel Core i7-12700H      |         14 / 20 |     15.63 |                      8 | 0.606 ± 0.022 |                 158.5 |                       3.98× |                   -16.3% |
| Device D | Intel Family 6, Model 198 |         14 / 14 |     31.70 |                      4 | 0.969 ± 0.078 |                  99.5 |                       1.61× |                   +48.8% |
| Device E | Intel Family 6, Model 183 |         14 / 20 |     15.63 |                      4 | 1.711 ± 1.099 |                  68.2 |                       2.54× |                   +35.1% |

![Per-device batch times with five observations and mean plus or minus sample standard deviation](figures/01-batch-time-variability.png)

**Figure 1.** Measured batch times by device and configuration. Device E uses an expanded vertical scale so its late slowdowns remain visible.

![Speedup and throughput curves for Devices A through E](figures/02-scaling-and-throughput.png)

**Figure 2.** Speedup relative to each device’s own sequential baseline, paired with absolute throughput. The dashed line marks 1× speedup.

![Pool efficiency, observed mean CPU and sampled peak memory for Devices A through E](figures/03-cpu-memory-efficiency.png)

**Figure 3.** Pool efficiency, observed CPU use and sampled peak RSS. The dashed line marks 100% pool efficiency. CPU values above 100% represent work across more than one logical core.

| Device   | Configuration | Mean ± SD (s) | Min–max (s) | Throughput (images/s) | Speedup (×) | Pool efficiency (%) | Mean CPU (%) | Peak sampled RSS (MiB) |
| -------- | ------------- | ------------: | ----------: | --------------------: | ----------: | ------------------: | -----------: | ---------------------: |
| Device A | Sequential    | 3.200 ± 0.300 | 2.989–3.714 |                  30.2 |        1.00 |                   — |         99.5 |                   74.5 |
| Device A | 1 worker      | 3.116 ± 0.054 | 3.060–3.192 |                  30.8 |        1.03 |               102.7 |        110.9 |                  101.1 |
| Device A | 2 workers     | 1.927 ± 0.115 | 1.818–2.067 |                  50.0 |        1.66 |                83.1 |        204.6 |                  153.0 |
| Device A | 4 workers     | 1.302 ± 0.060 | 1.245–1.385 |                  73.9 |        2.46 |                61.5 |        384.9 |                  214.2 |
| Device A | 8 workers     | 1.121 ± 0.040 | 1.067–1.159 |                  85.7 |        2.86 |                35.7 |        706.0 |                  375.7 |
| Device B | Sequential    | 1.847 ± 0.361 | 1.648–2.487 |                  53.3 |        1.00 |                   — |         99.1 |                   71.6 |
| Device B | 1 worker      | 1.822 ± 0.047 | 1.749–1.862 |                  52.7 |        1.01 |               101.4 |        106.3 |                   98.9 |
| Device B | 2 workers     | 1.216 ± 0.072 | 1.157–1.337 |                  79.1 |        1.52 |                75.9 |        197.4 |                  148.1 |
| Device B | 4 workers     | 0.831 ± 0.040 | 0.782–0.888 |                 115.7 |        2.22 |                55.6 |        381.0 |                  212.5 |
| Device B | 8 workers     | 0.799 ± 0.033 | 0.778–0.856 |                 120.3 |        2.31 |                28.9 |        684.5 |                  336.3 |
| Device C | Sequential    | 2.414 ± 0.063 | 2.350–2.494 |                  39.8 |        1.00 |                   — |         95.0 |                   71.8 |
| Device C | 1 worker      | 1.818 ± 0.038 | 1.771–1.869 |                  52.8 |        1.33 |               132.7 |        109.1 |                   97.3 |
| Device C | 2 workers     | 1.093 ± 0.019 | 1.068–1.113 |                  87.9 |        2.21 |               110.5 |        206.1 |                  150.6 |
| Device C | 4 workers     | 0.725 ± 0.048 | 0.683–0.804 |                 132.9 |        3.33 |                83.3 |        392.8 |                  209.7 |
| Device C | 8 workers     | 0.606 ± 0.022 | 0.572–0.626 |                 158.5 |        3.98 |                49.7 |        709.0 |                  336.6 |
| Device D | Sequential    | 1.558 ± 0.020 | 1.540–1.583 |                  61.6 |        1.00 |                   — |         98.4 |                   75.5 |
| Device D | 1 worker      | 1.766 ± 0.070 | 1.647–1.822 |                  54.4 |        0.88 |                88.2 |        102.1 |                  104.2 |
| Device D | 2 workers     | 1.152 ± 0.066 | 1.072–1.246 |                  83.5 |        1.35 |                67.6 |        191.9 |                  151.9 |
| Device D | 4 workers     | 0.969 ± 0.078 | 0.912–1.106 |                  99.5 |        1.61 |                40.2 |        295.5 |                  249.0 |
| Device D | 8 workers     | 1.442 ± 0.091 | 1.302–1.552 |                  66.8 |        1.08 |                13.5 |        232.8 |                  353.2 |
| Device E | Sequential    | 4.340 ± 3.541 | 1.747–9.512 |                  35.8 |        1.00 |                   — |         95.2 |                   73.5 |
| Device E | 1 worker      | 4.783 ± 3.624 | 2.017–9.077 |                  31.4 |        0.91 |                90.7 |        112.6 |                   99.1 |
| Device E | 2 workers     | 2.845 ± 1.933 | 1.394–4.997 |                  47.9 |        1.53 |                76.3 |        205.2 |                  144.9 |
| Device E | 4 workers     | 1.711 ± 1.099 | 1.186–3.678 |                  68.2 |        2.54 |                63.4 |        346.0 |                  241.5 |
| Device E | 8 workers     | 2.312 ± 1.098 | 1.488–3.591 |                  49.1 |        1.88 |                23.5 |        484.9 |                  339.8 |

## 4. Scaling trade-offs and variability

- Four workers delivered speedups from 1.61× to 3.33× across the five devices. Doubling from four to eight workers yielded smaller time reductions on Devices A, B and C than the preceding two-to-four-worker step. Device B improved by 3.8%, with overlapping observed 4- and 8-worker timing ranges.
- On Devices D and E, eight workers increased mean batch time by 48.8% and 35.1%, respectively, relative to four. All five devices used about 98–161 MiB more sampled peak RSS at eight workers. Four-worker efficiency ranged from 40.2% to 83.3%, compared with 13.5% to 49.7% at eight. Efficiency is a wall-time ratio relative to direct sequential execution and can exceed 100% when a pool beats that baseline by more than its requested worker count.
- Device E’s sequential mean was 4.340 s with a sample SD of 3.541 s and a 1.747–9.512 s range. Its three early sequential batches took 1.75–1.93 s. The final two took 6.59 s and 9.51 s. Several other configurations slowed in those same rounds. All observations were retained. The time pattern makes Device E’s ratio of means sensitive to session conditions and limits comparisons that rely on that ratio. The evidence cannot establish the cause.

![Device E measured batch times in order with rounds four and five shaded](figures/04-device-e-run-order.png)

**Figure 4.** Device E’s measured run order. The final two rounds are shaded to show when the largest slowdowns occurred.

| Device   | Measured batches with CPU / RSS | Missed observations (measured) | Missed observations (all batches) |
| -------- | ------------------------------: | -----------------------------: | --------------------------------: |
| Device A |                   25/25 / 25/25 |                              9 |                                 9 |
| Device B |                   25/25 / 25/25 |                              2 |                                 3 |
| Device C |                   25/25 / 25/25 |                              5 |                                 6 |
| Device D |                   25/25 / 25/25 |                             47 |                                56 |
| Device E |                   25/25 / 25/25 |                             62 |                                74 |

Every measured batch supplied CPU and memory evidence, and no trace was marked truncated. The missing observations reduce sample coverage. Sampled RSS may miss short peaks or count shared resident pages more than once. Worker counts describe the requested configuration and do not establish how many processes performed work.

## 5. Recorded decoded-output parity

Each device checked the 96 sequential reference outputs and recorded a full match for 2,784 subsequent output comparisons, including other warm-ups. Across all devices that is 480 reference checks and 13,920 comparisons. The v3 benchmark checked the expected file mapping, decoded grayscale mode, dimensions, pixels and output coverage after the timed batch. Every batch reported 96 verified outputs, zero issues and no unexpected output.

All 150 batches recorded the same ordered decoded-pixel SHA-256, `1252f467490f5f96b1863e0d197b3af5b73d2626abdbc384ebd02eb418736849`. Tachyron computes it from the concatenated lowercase SHA-256 hashes of decoded pixels in manifest order. Consolidation used Tachyron’s native reader to validate the receipts, then compared the recorded coverage and digests across different exported host identities. Both ZIP archives also passed CRC checks, and their worker summaries matched the recomputed statistics.

The successful-run PNGs were unavailable for independent re-decoding. This confirms agreement of the recorded decoded images across the tested executions. It does not establish identical PNG compression or metadata, independent correctness of the shared image algorithm, or equivalence under other runtime versions.

## 6. Scope and limitations

This experiment demonstrates that the fixed benchmark protocol ran to completion and recorded consistent decoded outputs on five Windows computers. Each device supplied one completed session. With five measurements per configuration, the variability statistics describe those sessions. OS cache state was uncontrolled. Power mode, thermal behavior, storage performance, other processes and scheduler conditions were not standardized or recorded consistently. Hardware and conditions vary together, so differences cannot be attributed to a specific component. The results cover one workload and transform and do not establish a universal best count, comprehensive device reliability or an unconditional performance ranking.

Adaptive worker selection was outside this experiment. The fixed sweep measured all five requested configurations. It does not establish the accuracy, stability or cost-effectiveness of a selector that would choose one of them. A separate validation would have to record actual adaptive decisions on held-out workloads and compare those decisions and their calibration cost against measured fixed-policy baselines.

## Supporting evidence

These tables are derived from the original benchmark exports. They support recomputing the reported summaries. The raw submissions, participant mapping and input archive are kept separately.

- [Hardware table (CSV)](hardware.csv) records the anonymized hardware and source fields.
- [Configuration summaries (CSV)](configuration-summary.csv) provide all 25 recomputed summaries with unrounded values.
- [Batch observations (CSV)](batch-observations.csv) provide all 150 anonymized batches, including warm-ups, execution order, evidence coverage and decoded hashes. CPU and memory fields contain batch-level telemetry summaries.
- [Experiment protocol (JSON)](protocol.json) records the shared provenance, worker settings, processing and timing policies, and reference fingerprints.
