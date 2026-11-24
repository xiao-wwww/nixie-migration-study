# 退出修复的失效关闭与资源回收边界再审

结论：在当前单可见 GPU、Hybrid 的串行迁移调度和已记录 API 覆盖范围内，未找到新 DEINITIALIZED 路径把失败变成同步成功或在 OS 确认退出前释放对应 SHM 的正常控制流。退出修复不保证驱动停止报告码 4；它使这类关闭阶段返回成为明确、可核验的终止取消。该结论由源代码路径审阅、CPU 隔离测试和实测调度取消共同支持，不能冒充真实 DMA 故障注入。

本次审阅没有修改 Rust。审阅源码 SHA-256 记录在 `exit-sync-source-manifest.json`。本审阅由该补丁作者进行更广调用链再审，不应描述为未参与实现的第三方代码评审。

## 调度许可

| 位置 | 核查结论 |
|---|---|
| `sidecar/src/schedule/mod.rs:190` | 每个阶段保留原 CUDA 结果；任何失败都返回 Err，`quiesce_end.sync_success=false`。码 4 不继续执行 CUDA cleanup。 |
| `sidecar/src/schedule/mod.rs:353,363` | 失败锁存；Enable 和再次 Disable 都拒绝，不能用重试覆盖失败状态。新的应用提交会停在关闭的 gate，而不是绕过许可。 |
| `daemon/src/runtime/schedule/scheduler.rs:808` | Disable 失败不产生 CUDA ACK；等待 `/proc` 确认死亡，超时仍返回原失败。等待与取消事件明确标记 `synchronized=false`、`migration_authorized=false`。 |
| `daemon/src/runtime/schedule/scheduler.rs:916` | Stop 目标总集与真正 `quiesced_pids` 分开；OS-dead PID 从传给迁移的授权集合剔除。后续计划仍检查所有源 PID 在授权集合中。 |
| `common/src/general.rs:91` | 非存在或 Z/X 状态视为退出；读失败等不确定情况视为仍存活，倾向停止而非提前授权。此轮未改为 pidfd 驱动的调度等待，也未进行 PID 快速复用测试。 |

`acknowledged_pids` 是为兼容旧 trace 保留的已解决 Stop 目标总集，不可单独理解为每个 PID 都有成功 CUDA 同步；审计必须同时读取 `os_confirmed_dead_pids` 和新增 `quiesced_pids`。新验证器检查这两个集合的分割关系。

## DEINITIALIZED 与 SHM

`sidecar/src/memory/streaming.rs:86,100` 不再清空 allocation 表或返回 AlreadyFreed。该路径设置失败/未静止标记，返回 `Failure{quiescent:false}`。事件句柄与部分 restore allocation 没有会隐式释放 CUDA 资源的 Rust Drop，因此走此分支时留给进程退出清理；后续排队请求也返回未静止失败。

D2H (`daemon/.../migration/execution.rs:820`) 在 RPC 返回未静止失败后保留 transfer guard，进入 `wait_for_uncertain_transfer_exit`。该等待不被普通迁移 cancel 分支包裹；完成 OS 检查之前不执行 `drop(guard)` 或 buffer release。普通 SHM 空间回收排除 incomplete 的 D2H reservation。

H2D (`execution.rs:1079,1102`) 在未静止失败后同样等待 OS 退出；不会到达成功分支的 SHM release。其源数据已在 SHM 表中，迁移协调器把 into-GPU PID 加入空间回收排除集合，防止并行 spill worker 把该源数据当作可复用空间 (`execution.rs:614,1423`)。

`run_checked` (`execution.rs:439`) 在错误或 30 秒 deadline 后仍等待所有受跟踪 worker；deadline 只触发停止/排空，不代表 DMA 完成。CPU 测试 `checked_uncertain_dma_keeps_shm_guard_until_os_confirmed_exit` 让真实存活的 CPU 子进程持有模拟不确定 DMA 的 reservation，证明取消时 guard/SHM 保留，杀死并等待该测试子进程后才恢复空闲块。此测试未执行 GPU DMA。

进程总体清理也需要检查：`ProcessControl` 在注册时持有 pidfd，常规退出事件来自 `proc_ctl.rs:69` 的 pidfd readiness；`daemon.rs:146` 收到后才统一清理 residual SHM/hostmem/disk。普通 RPC 连接关闭不直接等同这个退出通知。此审阅未把 daemon 自身崩溃、强制 abort 或运行时销毁造成的 I/O 错误覆盖为安全保证；现有 pidfd readiness 分支忽略其 Result 的错误值，这属于独立加固边界，当前实验没有触发，未擅自扩大本补丁范围。

## 剩余边界

- 本轮观察到的是 Disable 枚举阶段码 4，再由 OS 确认退出。迁移 copy/event 中途码 4 的 GPU 故障分支未实测。
- 不确定 DMA 所属进程一直存活时，SHM 会一直隔离并阻止该迁移完成；这是失效关闭行为，不是有界恢复或自动重试承诺。
- 仅覆盖当前代码记录/拦截的 API 与限定配置，不证明任意外部 CUDA driver 调用、多个提交线程、额外 context、CUDA Graph、daemon 崩溃恢复等场景。
- 源代码中的 `AlreadyFreed` 仍用于确切无效/代际不符的 allocation 身份；它不是关闭阶段码 4 的替代回应，且不计作成功搬移字节。

没有为图表清理、改写失败事件或改动已完成 runs。实际数据比较与模型状态迁移覆盖另见逐轮报告。
