# Conditional three-job actual-state capacity pilot

Status: CPU design prepared; no new GPU run. Execute only after the existing formal/mixed cohorts and the monitor timeout issue have been resolved. This is one additional exploratory feasibility point, not part of the frozen pair-performance matrix.

## Fixed workload and controls

Three independent unmodified `capacity_worker.py` jobs, W12288, batch128, seeds41/42/43, 64 optimizer steps, 2048 evaluation samples. Original worker SHA-256: `efef24ed30f156874aef415af91b9a00a075cf1ad281b1cb531a397f6769d347`. Keep FP32 eager, deterministic execution, one host thread, Adam foreach=False and stable gradient storage. No cache trimming or dummy allocations.

Exact Native solo references already exist and have 64 steps:

- Seed41: `20261024-031756-169630-solo-w12288-s41-n1`, sampled physical increment 4,105,175,040 B.
- Seed42: `20261024-031812-018884-solo-w12288-s42-n1`, sampled physical increment 4,102,029,312 B.
- Seed43: `20261024-031827-820138-solo-w12288-s43-n1`, sampled physical increment 4,125,097,984 B.

Keep one common arrival time for all three jobs and count initialization, staging, queueing, evaluation and full hash in end-to-end time. Planned controls, each attempted once:

1. Native concurrent admission using a conservative measured peak of 4,125,097,984 B per job. Predictable refusal is recorded as NOT_RUN_SAFETY, never measured OOM; do not launch if the predeclared admission fails.
2. Native FIFO admission: all requests arrive together; only the prior process's successful OS exit admits the next. Full same workload, not reduced steps or dropped arrivals.
3. Nixie Hybrid, max_active=2, quantum250ms, managed4096MiB, SHM2048MiB, HostMem256MiB, burst0. Three registered jobs do not mean three execution slots. Stage A through first step and hold; then B through first step and hold; then C. Release continuation only after all three first-step-ready records exist. Keep all64 steps and the original300s controller deadline (worker wait280s). Do not increase the deadline after observing a timeout or rerun a failed attempt into the same cohort.

All three jobs use fixed interactive priority confirmed after the first CUDA initialization (stage>=2) and before their first optimizer step, matching the capacity matrix. The Native controls do not require priority intervention.

## What makes this point useful

Each job has exactly 2,572,419,232 B of distinct model, gradient and two Adam moment storages. Three jobs total **7,717,257,696 B (about7.187GiB)**. This is real computation state, not a sum of independent peaks or an allocation holder. It exceeds the recent prelaunch physical-free observations of about6.2GiB, and exceeds the corresponding operational capacity after the1GiB safety reserve. It remains below the entire GPU's8,546,942,976 B total.

Success could establish actual state coexistence and completion beyond that run's **prelaunch available-memory baseline**, with lower-tier migration evidence. It must not be described as state exceeding total card memory or an independently established hard OOM. External/display occupancy can change; sampled NVML and the declared baseline remain separate from continuously measured application-owned physical residency.

## Resource and protocol admission

- Required launch GPU free: `4096+3*384+1024=6272MiB` (6,576,668,672 B). This leaves only tens of MiB beyond the threshold in recent baselines. If the live measurement is lower, record safety refusal; do not lower the floor, allowance or managed cap to obtain a result.
- Keep GPU free>=1024MiB and MemAvailable>=1536MiB at every observed stage/periodic sample. Existing `physical()` delegates to `launcher.resources()`, which actively rejects GPU free below1GiB; it is not merely a post-hoc check. Unknown GPU measurements must not be treated as free memory. Any revised monitor must be versioned and preserve the safety window.
- The original launch RAM projection is768MiB per client. SHM registration, temporary layer initialization, host backing, page cache and the third Python process can reduce headroom beyond that projection. Staging and ongoing observed guards remain required. The two-job repaired gate had controller minimum MemAvailable2,668,900,352 B, which is evidence of some margin, not a proof the third job fits.
- `/tmp/nixie.pagebuffer` is the source-default disk backing path. Before this pilot, verify its actual mount is disk-backed and has at least12GiB free; retain at least2GiB free during execution. This conservative eligibility threshold covers expected spill,128MiB extent rounding and logs; it is not a derived hard upper bound. No tmpfs backing, storage relocation, dependency install, driver change or WSL RAM change is authorized by this design.
- Under SHM2048MiB, `try_reserve` rejects an existing PID's share when its requested rounded blocks plus256MiB reach the pool size. Thus an existing PID's accepted share is strictly below1792MiB; it cannot keep its whole2453.25MiB real state in SHM. Max128MiB handles permit streaming through SHM, and HostMem overflow may fall back to disk. The source supports multiple registered PIDs; max_active limits execution permits, not registered-process count. This does not prove the larger spill schedule will complete.

The worker retains inactive CUDA allocator cache. All three Native references have reserved peak3,944,742,912 B (3762MiB), so three cached working allocations can reach11286MiB, well above just the7360MiB real-state subtotal. Even with4096MiB managed,2048MiB SHM and256MiB host backing, roughly4886MiB of payload could require disk, before per-extent rounding and transient duplication. Do not budget disk from real-state bytes alone. The two-job repaired gate already observed about1.88GiB of disk usage.

The planner and readiness code have no explicit two-registered-PID limit. A second independent source review found one incoming H2D per device, sequential D2H over multiple source PIDs, and reclaimable completed SHM from other PIDs. Outbound backend copying does not require another SHM reservation, so the added PID does not introduce an obvious mandatory circular reservation wait. With only128MiB blocks the same-PID accepted SHM maximum is1664MiB; with general2MiB blocks it is strictly below1792MiB. This is not a general deadlock-freedom proof. The additional point still exercises new aggregate spill pressure: SHM space reclamation, completed-producer readiness, fallback HostMem→Storage and ordered drain require the same strict independent checks. The existing30s migration deadline remains unchanged. A storage/plan failure is retained and classified, not converted into a resource success.

## Acceptance and stopping

Require all192 ordered losses (64 per seed), final full model/Adam hashes, accuracy, effective samples and worker identity to match the exact Native solos. Require original successful completion plus OS exit0 for every job. Independently validate the held first-step interval for all three and full-state counts/bytes; source-backed retention after that interval is separately labeled.

Keep strict and terminal-adapted protocol/storage/cuBLAS reports, the backend reservation/ready/consumer checker, all raw task/daemon/sampler logs and configuration/build hashes. At least one real GPU migration must be independently established; complete bidirectional storage attribution is reported separately and cannot be inferred from a top-level PASS. Cancellation contributes zero copied bytes.

First safety, liveness, monitor, numerical or protocol failure stops this pilot. Preserve source FAIL/NOT_RUN_SAFETY, exact time/reason and partial state observations. The pair gate took159.333s at32steps with expensive evaluation/hash; there is no evidence that three jobs at64steps will finish within300s. Timeout is an informative bounded-feasibility failure, not permission to extend time.

Final reporting keeps these three requests and their Native controls in a separate exploratory cohort. It does not pool one successful pilot with the three-repeat pair matrix, tune policy from the pilot, replace earlier failures or claim a throughput advantage.
