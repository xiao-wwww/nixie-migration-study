# Independent results review — 2026-10-23

Read-only evidence review of the local mirrored run artifacts. No source edits, tests, GPU workloads or live-daemon interactions were performed by this reviewer. Numbers below were checked against saved process snapshots, raw structured daemon events, task logs, command logs and final-state artifacts rather than treating CLI exit 0 as migration proof.

## Reviewed full-residency examples

| Evidence | Few-large r1 | Many-small r1 |
|---|---:|---:|
| Run | `20261023-021356-169854-diagnostic-full-residency-few-large-r1` | `20261023-021431-660781-diagnostic-full-residency-many-small-r1` |
| PID | 88258 | 96532 |
| Workload logical WSS | 134,217,728 B (128 MiB) | 134,217,728 B (128 MiB) |
| Tracked allocation bytes before eviction | 169,869,312 B (162 MiB) | 157,286,400 B (150 MiB) |
| Tracked bytes on GPU after eviction | 0 | 0 |
| Tracked bytes on GPU after restore | 169,869,312 B | 157,286,400 B |
| Handles copied in each of four directions | 10 | 66 |
| Actual bytes copied in each direction | 169,869,312 B | 157,286,400 B |
| Failed copy end records | 0 | 0 |
| Final logical buffers checked | 8 | 128 |
| Final FP32 elements checked | 33,554,432 | 33,554,432 |
| Final checksum / expected checksum | 4,278,190,080 / 4,278,190,080 | 4,412,145,664 / 4,412,145,664 |
| Task exit code | 0 | 0 |

Both cases retain `before-processes.log`, `after-d2h-processes.log`, `after-host-status.log`, `after-shm-status.log`, `after-restore-processes.log`, `commands.jsonl`, `launch-commands.jsonl`, `control-events.jsonl`, full daemon trace and task logs. The command log shows D2H and H2D requested the measured exact tracked bytes; the earlier mismatched 32/256 MiB diagnostic request issue is absent in these runs.

For each case, raw `NIXIE_EVENT` end records confirm all four directions GPU→SHM→HostMem→SHM→GPU with positive exact bytes and success=true. Direction transitions are sequential in CLOCK_MONOTONIC time. Final H2D completion precedes HOLD end and the full final checksum/min/max verification. Backend snapshots show the same target PID, positive HostMem residency followed by SHM residency and zero HostMem. There is no Disk spill in these selected examples.

`on_gpu_size=0` here means all tracked Nixie allocation handles were evicted. It does **not** mean the GPU has zero total usage or that CUDA context/control-plane/untracked library memory was evicted. Raw status still shows other GPU usage around 2.5 GiB. Actual transferred bytes are larger than logical tensor WSS because allocator reservation and managed blocks are distinct quantities.

## Entire mirrored run inventory

At review time there are **53 run directories: 51 reported PASS, 2 reported FAIL**. No failed run was removed from the mirrored evidence.

All **13 positive diagnostic cases** passed: seven partial-eviction cases at 33,554,432 B and six full-tracked-residency cases (three few-large, three many-small). Each has four-direction success assertions, exit 0 for every task, zero parser failed-copy reports and zero raw uppercase ERROR/panic/worker-failure lines in its daemon trace. The dual partial case has two task exit codes `[0, 0]`; full-residency cases reviewed here are single-target diagnostics.

The two preserved workload failures are:

1. `20261023-020044-607905-P-768-nixie-single`: original binary/workload did not reach the ready barrier in time; launcher recorded `Workload ready timeout` and task exit `-15` following SIGTERM. An empty-plan early-return mitigation was subsequently added, and postbuild P768 single/dual runs passed. This evidence does not establish the original hang's root cause.
2. `20261023-020952-427918-cap96-WSS128-budget-rejection`: expected budget-rejection experiment, task exit `1`. Raw workload log records OutOfMemoryError after 96 MiB logical allocation while attempting another 16 MiB under the 96 MiB per-process cap. The OOM message's “0 bytes free” is the intercepted budget view, not evidence that physical GPU VRAM was exhausted.

Build/preflight command evidence additionally retains an initial release-build exit `101` and a status-before timeout `124`; these are separate command failures, not extra workload runs. Rejection experiments produce expected daemon warnings; they must not be presented as unexplained migration errors or silently discarded.

## Final saved state

Saved `env/final/final-state.json` records the restored daemon configuration: SHM 128 MiB, HostMem 256 MiB, `g:0.5`, auto-prefetch false, diagnostic eviction false and event trace false. The registered process list is empty and the named SHM size is 134,217,728 B. The final default dual smoke is PASS with exit codes `[0, 0]`, both task complete-success assertions true, no launcher errors and observed maximum device process count 2. The bounds test independently retains three timed rejection messages (zero bytes, 512 MiB above the cap, and unsupported GPU-to-HostMem), no residency change and exit 0. These are saved snapshots, not a claim that this reviewer queried the live daemon.

## Gate boundary

- Process registration and single/dual CUDA correctness have real evidence.
- The reproducible harness, raw command logging, status sampling, monotonic per-buffer migration events and final data checks are operational.
- Bounded explicit **diagnostic** migration and restoration of all tracked allocation handles are evidenced, including the HostMem backend roundtrip and full 128 MiB workload integrity checks. This establishes that these WSL migration paths can work under the tested configuration.
- Default-policy migration under natural GPU residency pressure remains **unverified**. The configured device limit is a per-process logical allocation cap, so a global oversubscription ratio is undefined without an explicit global residency budget. Expected cap rejection is not migration evidence.
- These CPU HOLD diagnostics do not measure effective switching delay, overlapping-kernel execution, throughput benefit, tail latency/fairness, or default scheduler pressure-triggered eviction. Gate 4 and research policy claims remain unverified.
- Few-large and many-small have equal logical WSS but different actual managed bytes and handle counts. Their raw traces are useful initial allocation-pattern evidence; any latency comparison must control or disclose those differences, CPU/Python overhead, synchronization and polling. No allocation-aware optimization benefit or policy improvement has been established.

Conclusion: evidence supports successful bounded diagnostic GPU↔SHM↔HostMem migration with full-data recovery in this environment. It must remain distinct from natural-pressure scheduling reproduction and performance/optimization claims.
