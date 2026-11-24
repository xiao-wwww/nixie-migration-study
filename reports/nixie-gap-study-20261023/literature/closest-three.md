# G2 closest-three mechanism audit

Audit date: 2026-10-23, Asia/Shanghai. Status: **LITERATURE_AUDITED; implementation reproduction UNVERIFIED**. This is a bounded source audit, not a novelty certificate. The user plan supplies questions; the papers supply the evidence. No GPU work or Nixie source changes were performed for this audit.

The complete Nixie PDF and both complete arXiv HTML bodies, including evaluation and related work, were read. Nixie and Valve PDF text was independently extracted locally. Downloaded originals, URLs, retrieval times and SHA256 are in [closest-source-manifest.json](closest-source-manifest.json); extraction outputs are indexed in [extraction-manifest.json](extraction-manifest.json). MOLT PDF download failed with an SSL error; its complete v1 HTML was accessible and saved. This does **not** make MOLT's mechanism unknown. PDF page numbers for MOLT remain unverified; section references identify the HTML precisely.

UNKNOWN means the inspected primary sources did not establish the fact. It does not mean unsupported. Publication status is fixed to the versions below; no conference acceptance is inferred for either arXiv paper. All descriptions are paraphrases. A paper's measured result is not a measurement on this user's machine.

## Nixie

| Field | Primary-source finding |
|---|---|
| Full title | **Nixie: Efficient, Transparent Temporal Multiplexing for Consumer GPUs** |
| Version / location | OSDI 2026, pp. 2085–2101. §§3–6, 8; artifact appendix. PDF includes a cover page. |
| Platform | RTX 5090 32GB; Debian 12; CUDA 12.9; driver 580.95.05 (§7). |
| Application / driver changes | Neither required (§4). |
| Semantics | CUDA allocation/interposition, no tensor semantics (§8). |
| Residency / execution | One active application; retained/prefetched residency; spatial integration proposed (§§3,8). |
| Reclaim granularity | Chunks capped at 128MB; 2MB transfer blocks (§5.1). |
| In-flight protection | Block new kernels, CUDA-synchronize outgoing application (§4). |
| State | Preserve bytes and virtual addresses through migration (§§4–5). |
| SLO | Infer interactivity; measure response/throughput; no configured deadline established (§§6–7). |
| Closest overlap | Transparent stateful migration and compute/memory coordination. |

Same objective: responsive sharing under memory contention. Different premise: principally near-capacity applications and temporal execution. The remaining **hypothesis** is interference on a non-victim during another process's reclamation. Existing extension code or a simple victim-only baseline eliminating that interference would defeat the proposed distinction. [Paper, especially §§4–5 and 8](https://www.usenix.org/system/files/osdi26-xu-yechen.pdf#page=5).

Code is public: [runtime](https://github.com/XOR-op/Nixie), [evaluation](https://github.com/XOR-op/nixie-eval), Apache-2.0. The [evaluation README](https://github.com/XOR-op/nixie-eval/blob/main/README.md) recommends **b7466db682cecc0b8a566e814701191d466a0a93** for paper evaluation, using the earlier internal name `nihilphase`. This differs from the user's current `eebf583…` baseline. Paper reproduction requires the recommended revision, evaluation configuration, model weights and appropriate capacity; local execution was not attempted here. The saved upstream README specifies Rust ≥1.90. Current `main` is mutable; its downloaded SHA fixes what was read, not a claim that current `main` equals the publication artifact.

## Valve

| Field | Primary-source finding |
|---|---|
| Full title | **Valve: Production Online–Offline Inference Colocation with Jointly-Bounded Preemption Latency and Rate** |
| Version / location | arXiv:2604.07874v1, 2026-04-09; §§4–5, PDF pp.4–6; §7, pp.6–8. |
| Platform | Pascal+ channel control; Turing+ optimization. Exact GPU/OS/CUDA/driver versions UNKNOWN. |
| Application / driver changes | Framework callback <20 lines; one driver line for multi-GPU optimization (§§4–5). |
| Semantics | Request/token/KV identity and framework recomputation (§5). |
| Residency / execution | Shared VMM pool; online-busy disables all offline channels (§§3–4). |
| Reclaim granularity | Selected handles; sub-layer reclamation (§5). |
| In-flight protection | Hardware channel suspension; quarantine remapping (§§4–5). |
| State | Retain tokens; invalidate affected KV/intermediates; recompute (§5). |
| SLO | Online production latency; offline normalized-throughput SLA (§§2,6). Exact targets UNKNOWN. |
| Code / reproduction | Public artifact, exact revisions and traces UNKNOWN. |

Same objective: low-interference dynamic reclamation. Different premise: KV invalidation and framework recovery. The candidate needs opaque-state preservation across independent CUDA applications. Discovery of a general lossless migration mode would weaken that distinction. Merely using selective eviction or dynamic reservation is already overlapping. [Valve §§4–5](https://arxiv.org/html/2604.07874v1#S5).

## MOLT

| Field | Primary-source finding |
|---|---|
| Full title | **MOLT: A Fine-Grained GPU Memory Sharing System for LLM Serving with Opportunistic Fine-Tuning** |
| Version / location | arXiv:2610.05748v1, 2026-10-05; §§4.2–4.4,5.1. PDF pages UNKNOWN. |
| Platform | H100 SXM/B200; TP1/2/4 (§5.1). Driver/OS/CUDA UNKNOWN. |
| Application / driver changes | vLLM 0.11.0 patch; LLMStation PyTorch 2.8.0 extension. Driver changes UNKNOWN. |
| Semantics | Saved-activation identities, layers, recomputation costs (§4). |
| Residency / execution | Shared weights/pool; LLMStation execution interleaving (§§4,5.1). SM concurrency UNKNOWN. |
| Reclaim granularity | One activation slot; CUDA VMM (§4). |
| In-flight protection | Enqueued flags, completion callbacks, frozen dispatch snapshot, TP-window union, dispatch cap (§4.4). |
| State | Keep step/progress; recompute unbacked activations; persistent state remains (§§3.2,4.3). |
| SLO | TTFT and TPOT each ≤3× standalone mean (§5.1). |
| Code / reproduction | Public artifact/revision UNKNOWN; requires integrated stack and models. |

Same objective: reclaim memory while preserving useful progress. Different premise: activation recomputability. Opaque-state lossless migration remains only a candidate distinction; a generalized non-recomputable-state path could defeat it. Protection snapshots and submission throttling alone are already overlapping. [MOLT §§4.3–4.4](https://arxiv.org/html/2610.05748v1#S4.SS4).

## Implications for the next experiments (audit inference, not literature results)

1. “透明”“Hybrid”“保留进度”“在途保护”不能单独作为新贡献标签。需要先证明具体机制在本计划限定的真实应用和压力下留下了什么代价。
2. 将问题固定为：回收独立 B 的状态时，仍驻留 A 的额外停顿由什么阶段造成；完整 byte-preserving 路径是否确实比语义重算更合适。不得将应用状态笼统称为理论上不可重算。
3. 必须先测全组暂停、直接仅停安全 victim、简单容量准入、预留/滞回及调优时间片。若这些消除缺口，停止复杂机制扩展。
4. 三篇没有提供可直接搬用到本机的 MPS＋Nixie VMM 兼容性证据。文献里的 colocation / interleaving 不等于本机设备并发证明。
5. MOLT 的 `pinned pool` 指不参加 handover 的 GPU 常驻池；不能与 Nixie 的 CPU pinned / SHM 层混淆。
6. Valve 正文 §7.1 写部署 8045 卡，摘要/结论写 8054 卡，存在原文内部差异；本审计不修正，也不依赖该规模判断机制。

## Missing evidence / reproduction contract

| Item | Status and minimal next evidence |
|---|---|
| Nixie publication runtime vs local baseline | Different named revisions; parent G0 inventory must preserve both and isolate B2. |
| Valve code availability | UNKNOWN after paper/arXiv inspection and bounded title/author search; need author artifact/release and exact stack, not an unofficial approximate implementation labeled Valve. |
| MOLT code availability | UNKNOWN after paper/arXiv inspection and first-author public profile; profile links the paper, not a verified runnable release. [Author profile](https://github.com/Blueblack319). |
| General CUDA semantics coverage | These three sources do not prove the current modified shim's coverage; actual application API tracing and versioned rejection matrix are required. |
| Novelty / Go decision | INCONCLUSIVE until G1–G3 real workload, simple strong baselines, capacity accounting and latency attribution exist. This audit does not authorize G5. |

The three-paper audit is only the closest-work component of G2; BLESS, Prism, LithOS, TGS and the correct Quilt paper are separate required entries.
