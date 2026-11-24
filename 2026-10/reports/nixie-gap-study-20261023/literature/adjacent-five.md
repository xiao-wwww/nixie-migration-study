# G2 adjacent-work mechanism audit

Audit date: 2026-10-23, Asia/Shanghai. This is a literature audit, not a reproduction result. Four papers were read beyond their abstracts at the mechanism/implementation sections below; Quilt remains PARTIAL. PDF pages are 1-based, including the USENIX cover for TGS. UNKNOWN means insufficient evidence, never “unsupported.” No GPU experiment, package installation, driver change, or Nixie source edit was performed by this audit.

## BLESS — FULLTEXT_SECTIONS_READ

[Improving GPU Sharing Performance through Adaptive Bubbleless Spatial-Temporal Sharing](https://jamesthez.github.io/files/bless-eurosys25.pdf), EuroSys 2025, DOI 10.1145/3689031.3696070, pp. 573–588.

| Field | Audited finding |
|---|---|
| Mechanism anchors | §4.1–4.5 / §5–6.1; PDF pp. 5–9 |
| Platform | A100 40GB; Ubuntu 20.04; CUDA 11.8 |
| Application changes | Inference: nnfusion/TVM; training: PyTorch interception/remoting |
| Driver changes | Userspace wrappers/MPS; driver-source patch UNKNOWN |
| Semantics | Stationary deterministic kernel patterns; offline per-quota profiling |
| Residency/execution | Preallocated mapped client memory; MPS contexts; adaptive kernel squads |
| Capacity/reclamation | §4.2.2 deployment checks available memory; oversubscription protocol UNKNOWN |
| In-flight protection | §4.5.2 awaits preceding context kernels; §5 synchronization |
| State retention | Resident state; eviction/recovery/recomputation protocol UNKNOWN |
| SLO source | §6.1 isolated execution with assigned SM quota (“ISO”) |
| Code | Author-linked implementation artifact UNKNOWN |
| Reproduction conditions | MPS affinity, profiles, kernel-level interception; Blackwell/WSL UNVERIFIED |
| Candidate overlap | Adaptive spatial/temporal scheduling already covered; physical state reclamation not established here |

## LithOS — FULLTEXT_SECTIONS_READ

[LithOS: An Operating System for Efficient Machine Learning on GPUs](https://www.pdl.cmu.edu/PDL-FTP/BigLearning/lithos_sosp25.pdf), SOSP 2025, DOI 10.1145/3731569.3764818. Audited conference PDF, not the earlier arXiv v1.

| Field | Audited finding |
|---|---|
| Mechanism anchors | §5.1–5.4; §6–7; §8.4 Memory Contention; PDF pp. 5–7, 9–10, 14 |
| Platform | A100 40GB; Ubuntu 22.04; CUDA 12.6; PyTorch 2.3 |
| Application changes | Unmodified frameworks; driver-API interposition |
| Driver/hardware dependency | MPS; reverse-engineered QMD/TPC mappings; no driver-source patch described |
| Semantics | Binary kernels; no source/PTX; inferred batch boundaries |
| Residency/execution | Resident models; TPC quotas/stealing and block-range atomization |
| Reclamation | TPCs/atoms; §8.4 excludes capacity contention from evaluation |
| In-flight protection | §5.3 tracked sync queues, bounded outstanding work; no memory-eviction protocol established |
| State retention | Each original block executes once; cooperative/persistent kernels disable atomization/stealing |
| SLO source | §7 MLPerf latency constraints; latency/throughput objectives |
| Code | Verified author release UNKNOWN; similarly named repositories excluded |
| Reproduction conditions | Architecture-specific QMD; A30/A100/H100/L4 functionality reported; Blackwell UNVERIFIED |
| Candidate overlap | Transparent queue control already covered; CPU state-swapping is explicitly outside author-described scope |

The last scope statement is also explicit in the author's [limitations section](https://www.cs.cmu.edu/~csd-phd-blog/2025/lithos/#limitations-and-what-we-dont-yet-do). It is not an inference from omission.

## Prism — FULLTEXT_SECTIONS_READ

[Prism: Cost-Efficient Multi-LLM Serving via GPU Memory Ballooning](https://arxiv.org/html/2505.04021v3), arXiv:2505.04021v3, 2026-06-10. The v3 text is the audited version.

| Field | Audited finding |
|---|---|
| Mechanism anchors | §5.1–5.3 / §6.1–6.2 / §7.1; PDF pp. 6–10 |
| Platform | H100-80GB cluster; Ubuntu 22.04; CUDA 12.4 |
| Application changes | SGLang integration, 22 lines; PyTorch elastic tensors; unchanged attention kernels |
| Driver changes | CUDA VMM shim; driver patch UNKNOWN |
| Semantics | Weights/KV/token layouts; request queues, lengths, deadlines |
| Residency/execution | Elastic colocated models; idle-model eviction; physical-page ballooning |
| Reclamation | 2MB pages; free KV capacity; idle-model weights |
| In-flight protection | §6.2 waits for request completion; generic DMA/lease/failure protocol UNKNOWN |
| State retention | Engine/VA pool retained; migration can transfer resident KV while source serves; pressured-decode recovery details UNKNOWN |
| SLO source | §7.1 dedicated P95 TTFT/TPOT, scaled |
| Code | kvcached public; complete control-plane artifact UNKNOWN |
| Reproduction conditions | Engine integration/VMM; optional NVLink/GDR; version pin required |
| Candidate overlap | Dynamic memory sharing and hybrid policy already covered; generic framework-agnostic state reclamation remains unestablished |

Current artifact conditions are separate from the paper: [kvcached README](https://github.com/ovg-project/kvcached/blob/3170a0abef78c41a309ccb545822e8d326947993/README.md) requires PyTorch ≥2.10 and lists SGLang/vLLM integration. Its observed main commit is `3170a0abef78c41a309ccb545822e8d326947993`; this is not asserted to be the paper's evaluated revision. Local PyTorch 2.9.1 does not satisfy that current requirement. No installation was attempted.

## TGS — FULLTEXT_SECTIONS_READ

[Transparent GPU Sharing in Container Clouds for Deep Learning Workloads](https://www.usenix.org/system/files/nsdi23-wu.pdf), NSDI 2023, pp. 69–85. Publication metadata: [USENIX](https://www.usenix.org/conference/nsdi23/presentation/wu).

| Field | Audited finding |
|---|---|
| Mechanism anchors | §3–5; §6/6.2; printed pp. 71–78; PDF pp. 4–11 |
| Platform | A100 40GB/V100 16GB; CUDA 11.2; driver 460.91.03; PyTorch 1.9.0 |
| Application changes | Transparent allocation/launch interposition; no framework changes |
| Driver changes | Stock CUDA UVM; no driver patch described |
| Semantics | Production/opportunistic priorities; kernel/block arrival-rate feedback; no tensor graph |
| Residency/execution | Separate contexts; adaptive opportunistic launch rate; not proof of SM concurrency |
| Reclamation | Managed-memory pages GPU↔host; preferred placement protects production allocations |
| In-flight protection | Delegated to CUDA UVM; explicit process-quiescence protocol UNKNOWN |
| State retention | Same virtual addresses, migrated data; no application recomputation mechanism described |
| SLO source | Production standalone arrival rate/throughput; not request-level TTFT SLO |
| Code | Author artifact public |
| Reproduction conditions | UVM demand migration and API interception; modern Blackwell/WSL support UNVERIFIED |
| Candidate overlap | Transparent state-preserving oversubscription already covered; any novelty needs measured interference beyond this baseline |

The [author artifact](https://github.com/pkusys/TGS/tree/e1c6a319cd3a91356c19508307966e79bf61cd36) was located at observed main commit `e1c6a319cd3a91356c19508307966e79bf61cd36`. Its README uses Docker images, build scripts, and legacy requirements (`grpcio` / `grpcio-tools` 1.40.0). These are artifact prerequisites, not evidence of local compatibility. The UVM images used for some comparison baselines must not be confused with the native mechanisms being compared. No reproduction was attempted by this audit.

## Quilt — PARTIAL_PRIMARY_TEXT, FULL PAPER BLOCKED

[Peak-memory-aware partitioning and scheduling for multi-tenant DNN model inference](https://www.sciencedirect.com/science/article/pii/S1383762126000147), Journal of Systems Architecture 173, 103696, April 2026, DOI 10.1016/j.sysarc.2026.103696. Author/title verified against the [institutional record](https://yonsei.elsevierpure.com/en/publications/peak-memory-aware-partitioning-and-scheduling-for-multi-tenant-dn/).

| Field | Audited finding |
|---|---|
| Evidence boundary | Institution abstract; publisher-indexed Introduction and section snippets; direct publisher fetch HTTP 403 |
| Section/page anchors | Publisher headings “Quilt compiler,” “Quilt scheduler,” “Evaluation”; section numbers/pages UNKNOWN |
| Platform | Snippet: RTX4090 24GB and Jetson Orin Nano |
| Application changes | ONNX input; ONNX-MLIR compiler/runtime integration |
| Driver changes | UNKNOWN |
| Semantics | Static tensor liveness, model graph, per-task memory/time estimates |
| Residency/execution | Compiled consecutive-layer tasks; task scheduling and yield |
| Reclamation | Task eviction; shared tensor pool; precise eviction protocol UNKNOWN |
| In-flight protection | UNKNOWN; full text required |
| State retention/recomputation | Shared tensors pooled; arbitrary live-state preservation UNKNOWN |
| SLO source | UNKNOWN |
| Code/reproduction | Author artifact UNKNOWN; compiler/model support must be established |
| Candidate overlap | Peak-memory admission/partitioning overlaps; semantic/compiler dependence is established, broader differences unresolved |

This is the model-partitioning Quilt, not a sparse-attention paper. Neither its full safety mechanism nor an absence of state preservation can be concluded from the available snippets. Full-paper access is a G2 audit gap.

## Implications for the current decision

These entries do not establish a new contribution. Treat “transparent,” “hybrid,” “state-preserving migration,” and “bounded outstanding work” as existing design territory. The discriminating experiment remains: under real capacity pressure, can the strongest simple baseline preserve application progress while avoiding a measured delay to an unrelated application? If it can, the candidate mechanism is unnecessary. If the distinction relies on unavailable framework semantics, narrow the scope before claiming generality.

## Reproducible audit receipts

- `adjacent-sources/download-index.json`: downloaded full-paper hashes plus the original WSL TGS TLS timeout. TGS later succeeded through Windows; see `audit-manifest.json` rather than treating the first failure as a missing paper.
- `adjacent-sources/web-capture-index.json`: primary artifact README/commit metadata, institutional page, author limitation page, and preserved publisher HTTP 403.
- `adjacent-sources/audit-manifest.json`: final local source hashes and evidence level. Raw source copies are read-only evidence for this phase; no older sealed result was changed.
- `adjacent-five.bib`: bibliographic records. Unknown conference pages/DOIs are intentionally not invented.

