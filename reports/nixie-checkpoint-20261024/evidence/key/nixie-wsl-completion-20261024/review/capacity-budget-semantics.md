# Capacity and budget semantics audit

2026-10-24. Read-only source and recorded-metadata audit. The frozen tuning/formal/mixed workloads and configuration were not changed.

The comparisons use the same physical machine and external safety floors. They do **not** impose the same physical-byte hard cap on Native and Nixie. In particular, Native's operational capacity `C` and Nixie's 4096 MiB managed-residency budget measure different quantities.

| Quantity | Definition and enforcement | Claim boundary |
|---|---|---|
| Physical device memory | NVML total, free and sampled usage on this Windows/WSL GPU | Includes display/system and other occupancy; samples can miss transient peaks |
| Native operational capacity `C` | Each run's measured baseline NVML free minus 1024 MiB | Safety-admission threshold, not an allocator-enforced hard cap |
| Native concurrent pressure proxy | Sum of measured Native solo physical-memory increments divided by `C` | Conservative because independent peaks need not coincide; refusal is not measured OOM |
| Nixie global managed-residency budget | 4096 MiB of on-GPU VMM-handle inventory, plus pending/restore admission checks | A tracked allocation subset, not total GPU physical occupancy |
| Nixie small and other memory | Requests below 2 MiB take the native allocation path; context/library and other nonmanaged occupancy remain outside the global VMM inventory | Global budget cannot alone enforce a total physical-memory ceiling |
| Nixie physical preflight allowance | Managed cap plus 384 MiB per client; two training clients use 4864 MiB, mixed three clients use 5248 MiB | Conservative launch projection, not a measured charge or runtime reservation |
| Common external safety policy | GPU free at least 1024 MiB and host MemAvailable at least 1536 MiB, with staged initialization and cancellation on sampled violations | Common safety floors do not make the two accounting domains identical |

For example, Native run `20261024-030526-451966-native-solo-screening-w8192-s41-n1` records baseline physical free 6,597,640,192 B and `C=5,523,898,368 B` (5.14453125 GiB). The fifth tuning run `20261024-040544-476320-quantum-tuning-w10240-s20-n2` records baseline free 6,621,757,440 B, managed cap 4,294,967,296 B and two nonmanaged allowances of 402,653,184 B. Its projected remaining free is 1,521,483,776 B. These are illustrative recorded cases, not a substituted global capacity value; aggregation must use each row's baseline.

## Why the tested maximum is 4096 MiB

This upper limit is present in the tested source, not only in the experiment driver. `src/common/src/constant.rs::parse_residency_budget` accepts even integer MiB values from 64 through 4096. `experimental_residency_budget` rejects invalid configuration. Its CPU test rejects 4098 MiB. The matrix selected the upper endpoint of this supported experimental range; it did not optimize a free global-memory cap.

An additional, distinct restriction exists in `src/sidecar/src/intercept.rs`: before an intercepted large allocation, the tracked per-process logical allocation total plus the 2 MiB-rounded new request must also fit this budget. `CURRENT_ALLOCATION_SIZE` includes tracked small allocations. Thus 4096 MiB is not only a global residency-control parameter; it also constrains large-allocation admission for a single process in this prototype. The separate original `--device-limit` logical-cap check remains in the same allocation path. Small requests below 2 MiB bypass the experimental large-allocation budget branch, so this is not an exhaustive physical or small-allocation hard cap either.

The Hybrid inventory sums `ProcessResidualData.allocations` on GPU; its admission guard tests resident plus pending/restore bytes. The normal residency path also derives headroom from handle inventory and retains the original internal 256 MiB physical free-space margin. The experiment's external 1024 MiB free-space floor is separate and stricter; the internal margin does not replace it.

Reviewed source SHA-256:

- `common/src/constant.rs`: `8bab69828173a6991281e519e3ca1be83e02cf22cd6ed06a5e62ed401a4cfaad`.
- `sidecar/src/intercept.rs`: `ee7dfc00c77628da8ca9c762e3c22f64351e64f9bd1db5e60dc87fcae35350f4`.
- `daemon/src/runtime/schedule/hybrid.rs`: `98d467c68f010c471bc87a579dda676fd9c14aa56ad3268c997be9769b53b20e`.

## Required interpretation

Temporal and Hybrid have the same 4096 MiB managed budget, source/build, backing pools and frozen workload, with their independently selected quantum. Native is a same-machine operational control with the same safety floors, not a byte-identical managed-cap implementation. There is no claim of an optimal global cap or a globally best scheduler.

Nixie success versus a conservative Native concurrent refusal does not establish superior physical capacity. Native FIFO completes the same requested work; the separate cache-aware live-state control also tests whether inactive allocator cache explains a refusal. W12288's joint logical model/gradient/Adam bytes, independent solo peaks, the 4096 MiB managed cap, and sampled physical GPU occupancy must remain separately labeled.

The Native W13312 solo result is an additional measured upper calibration. No Nixie W13312 run was part of the frozen matrix. Its absence is an experimental/prototype support boundary, not a measured failure, GPU hardware limit, or proof that it cannot run. Full physical-memory oversubscription and hard OOM remain unproved under the preserved safety floors.
