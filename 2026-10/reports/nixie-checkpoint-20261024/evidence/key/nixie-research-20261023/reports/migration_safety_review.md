# Migration safety review — 2026-10-23

This report is source inspection of the final compiled diagnostic design and its launcher action sequence. This reviewer performed no source edits, tests, workload execution or live-daemon interaction during the review. It does not certify an experiment result.

## Blocking script finding

Initial script evicted with a `32m` request but called diagnostic SHM-to-GPU restore through `control()`'s default `256m` request. The opt-in handler requires eligible whole handles to cover the requested bytes. Only approximately 32 MiB was evicted, so 256 MiB restore would be rejected even while CLI returned zero. Coordinator notified before forced tests. Correct request is the actual evicted byte count as a decimal string (`str(moved)`), or the same bounded original request. The CLI parser accepts bare integer bytes, not a `b` suffix.

## Checks needed to avoid a false PASS

- Negative test: no decrease in residency proves only no observed eviction. `expected_rejection_observed` requires the specific default-daemon rejection warning, retained in the run's daemon trace; an unsupported or ineffective request can also leave residency unchanged.
- Positive test: require per-buffer successful migration end events for GPU→SHM, SHM→HostMem, HostMem→SHM and SHM→GPU (when backend roundtrip requested), with positive actual bytes and no failed-copy reports. Merely reading `parser-summary.json` is not an assertion.
- Global positive HostMem/SHM status checks improve evidence but need zero starting backend occupancy or target-specific successful events for attribution. Aggregate status can include another process or an old run.
- Do not release the target's host HOLD until GPU bytes have returned exactly to the pre-eviction value and restoration has positive successful H2D evidence. The target does not allocate/free during HOLD, making this equality meaningful. The compiled diagnostic pre-Enable residual guard is a final defense after release, not a replacement for controller validation.
- Full final workload checksum/min/max validation and exit 0 remain necessary after restoration. Every requested step that is a no-op, incomplete or rejected must fail the migration gate, while preserving its logs.

## Final-source safety findings

The diagnostic path is enabled only by exact environment value `NIXIE_DIAGNOSTIC_EVICTION=1`. It rejects active targets, synchronizes after Disable, selects registered whole handles within a total 256 MiB cap, requires the corresponding SHM handle on restore and checks physical capacity. The action controller keeps the target on a host-only HOLD while issuing operations.

The diagnostic `active_client=None` path invokes the normal restoration planner before Enable. A fresh query for all off-GPU handles follows; missing response/channel errors or any remaining off-GPU handle return an error before setting Active or issuing Enable. This addresses the reviewed unmapped-handle resume path. `DataMigrationTask::run()` still returns unit and does not propagate every worker/RPC failure to its caller; individual events, fresh residency and final data validation remain decisive.

The internal restore check reserves 256 MiB physical headroom; experiment admission should retain the controller's 1 GiB free margin. Resource monitoring samples alone do not enforce stops while the controller is inside an action callback. The bounded 128 MiB workload, selected 32 MiB transfer and current physical free memory must be checked before execution rather than relying only on the diagnostic cap.

The no-work early return changes the normal empty-plan execution path independently of diagnostic mode. It is a mitigation for an observed empty-plan hang, not proof of the original hang's root cause.

## Exact limitations text for the results report

以下段落可以在真实运行证据具备后按实际结果保留；其中“已验证”必须有对应原始日志，不能提前视为本轮实测结论：

> 本轮采用显式开启的诊断迁移路径，在工作负载的 CPU HOLD 窗口请求有限的 GPU→SHM→HostMem→SHM→GPU 转移。该实验用于验证迁移通路、驻留变化和恢复后的数据完整性。它不证明默认调度器在自然显存压力下触发了相同迁移，不证明全局 GPU 显存超配，也不构成 Temporal Multiplexing 的性能收益结论。
>
> `--device-limit` 在当前源码中的含义是每进程逻辑分配上限；将两个任务 WSS 相加再除以该值，不能作为全局驻留预算的 OSR。没有显式全局驻留预算时，本文将全局 OSR 标为未定义。
>
> 迁移字节和耗时来自逐 buffer 的实际成功响应及 CLOCK_MONOTONIC 起止记录。该时间包含 RPC、同步和等待，不能解释为独立 DMA 耗时；相同数据经过多个方向时，会在各方向的传输量中重复计入。状态输出的容量值经过显示舍入，不能替代精确成功字节数。
>
> CLI 退出码 0 和汇总“Data migration completed”均不足以证明转移成功。每个方向仍须结合实际成功事件、目标进程驻留、恢复后的完整校验以及任务退出码判定。新增加的诊断前 Enable 保护只在诊断模式开启时生效，默认迁移错误传播问题仍需单独审计。
>
> 结果仅适用于本次 Windows/WSL2、RTX 5060 Laptop GPU、驱动和固定配置。当前有限样本不能推出服务器原生 Linux、较大 WSS、高 OSR 或长时间稳定性结论；未完成的 switching-latency 分解、队列尾延迟、公平性、分配模式优化、成本感知调度和 Hybrid 策略均保持未验证。

## Analysis caveat

Current `parser.py` aggregates end events directly, while `analyze.py` pairs start/end by destination. A backend fallback may emit intended HostMem in the start but actual Storage in the end; the analyzer then conservatively excludes the unmatched successful Storage end. This prevents a false success but loses the fallback operation from timing/bandwidth metrics. Actual fallback must be separately disclosed; add an operation identity or explicit intended destination before using such paths in quantitative comparisons.
