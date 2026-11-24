# 已死亡进程的迁移取消：实际结果与安全边界

新退出取消分支已在真实 GPU 实验中触发并通过独立检查。040544 tuning cohort 的 D2H 在 **destroy migration event** 阶段返回 CUDA_ERROR_DEINITIALIZED (4)；daemon 保留原 Failure/quiescent=false，等待 **122.574281 ms** 取得 OS 死亡证明后才取消，无成功复制 ACK、无无效 ready。另一 PID 继续完成两项 H2D，整个迁移 worker 排空后才 Enable，最终应用正常完成。两任务数值比较通过且 exit code 均为 0。

当前验证状态：统一 release 构建成功；迁移 CPU suite **35/35 PASS**；W10240 与 W12288 新门控数值/协议/顺序通过；上述真实退出分支独立 terminal audit 为 **PASS_OS_DEAD_NO_COPY**。旧异常轮的原始 FAIL、以及旧 storage checker 不认识无 RPC 取消而产生的 FAIL 均保留，不覆盖。物理页生命周期和任意中途 CUDA/DMA 故障仍不由这些结果穷尽证明。

## 实测退出阶段与后续进度：040544 cohort

`20261024-040544-476320-quantum-tuning-w10240-s20-n2` 的 cycle 55 首次触发本轮新分支。PID 968722、tid 969365、allocation `17<1>` 在 D2H 的 **destroy migration event** 阶段返回 CUDA_ERROR_DEINITIALIZED (4)，见 train1.log:1411。依据 streaming 源码的控制流，这个阶段位于成功 `cuEventSynchronize` 之后；这是源码推断，不是补造一个未记录的 CUDA 成功事件。此例证明退出时 event 清理失败分支得到覆盖，不能外推为任意正在执行的 DMA 故障均已实测。

| 事件 | CLOCK_MONOTONIC ns | 证据 |
|---|---:|---|
| `17<1>` D2H 开始 | 289886761324379 | daemon.trace.log:3187 |
| CUDA event destroy 失败，code 4 | 289886778930589 | train1.log:1411 |
| 原 Failure，quiescent=false | 289886782440819 | daemon.trace.log:3192 |
| OS 确认源进程死亡 | 289886905015100 | daemon.trace.log:3194 |
| `17<1>` 已提交操作取消 | 289886905032162 | daemon.trace.log:3194 |
| `23<1>` 未提交剩余条目取消 | 289886905124044 | daemon.trace.log:3197 |
| 另一 PID 967078 最后一项 H2D 完成 | 289886948410960 | daemon.trace.log:3209 |
| cycle 55 全部 worker 排空 | 289886948512721 | daemon.trace.log:3212 |
| 另一 PID Enable | 289886949610276 | daemon.trace.log:3216 |
| 另一应用 complete | 289887192613688 | train0.log:1556 |

原 Failure 到 OS 死亡证明间隔 122.574281 ms。两项取消各 128 MiB，只产生总计 256 MiB 的 ProcessExited 容量 token，取消复制字节均为 0；`17<1>` 的 SHM reservation 222 没有 ready 发布，`23<1>` 没有新 D2H RPC。死 PID 没有后续 GPU submission 或 Enable。另一 PID 在取消后仍完成两项 H2D，然后等待整个 cycle 排空才获得 Enable，最后正常完成并退出 0。该 PID 的最后训练 step 早于本次取消，因此这里证明的是剩余评估/状态导出和应用收尾继续完成，而不是新训练 step 吞吐。

原始 results=PASS，两任务 exit code=0，独立完整数值比较通过；独立 terminal audit=PASS_OS_DEAD_NO_COPY（1 submitted + 1 unsubmitted），backend-order=PASS_ORDERED_EVIDENCE。旧 storage checker 将无 RPC 取消误配为缺失 start 而留下的 FAIL 由根代理/独立验证代理保留并另做适配，不在本报告中覆盖或删改。逐条提取、文件 SHA-256、行号、原始 verdict 和无后续非法活动检查见 `analysis/exit-lifecycle/terminal-gpu-040544.json`。

## 历史失败（原始结果保持不变）

`capacity-runs/20261024-034034-776773-hybrid-backend-ready-gate-w10240-s20-n2` 整轮仍为 FAIL。train1 PID 890551 已完成数值计算并退出 0，但其退出期间 D2H 失败导致 Hybrid 全局停止，train0 随后被控制器取消。应用完成仅是背景事实，没有用于运行时决定释放资源。

最后一次 Stop（seq 76）的六项 CUDA 阶段均成功，quiesce_end 为 true，时间 288374749540345。allocation `19<1>` 在 288374857510716 开始 D2H；sidecar 在 288374870460888 记录 CUDA_ERROR_DEINITIALIZED (4)、quiescent=false、metadata_preserved=true。daemon 在等待 OS 确认死亡之前已将这条 Failure 写入全局失败状态，其他 worker 因此取消；在 288374976090832 报告 hybrid_failure。

旧版 streaming 的 shutdown 事件没有精确 CUDA 调用阶段。不能从上述时间反推是 context selection、copy、event synchronization、unmap 或 release。该旧轮具体阶段保持未测量，新版仅增加后续可用的精确记录。

## 取消规则

本轮不是 code 4 特例。RPC 类型 `MigrationResponse::Failure` 的原始 reason 与 quiescent 字段首先完整记录，然后最多等待 1.2 秒观察 OS 进程死亡。等待期间原 SHM reservation 不完成发布、不回收。只有 `/proc` 显示进程消失或 Z/X 状态，才能将该进程尚未完成的操作作为 **已死亡所有者取消**。

取消不表示数据已拷贝、DMA 曾同步成功或 CUDA 错误已恢复。故障字节不产生 SHM ready，不进入后端。对应的真实 GPU 容量由独立内部 `ProcessExited` token 表示，与 `Copied` 和真正匹配的 `AlreadyFreed` 分开；不再构造假的 RPC AlreadyFreed 响应。每条容量来自不可变计划的一个 allocation，按 PID、global device、带 generation 的 handle 去重，禁止重计已成功条目。

仍存活的 Failure 在窗口结束后按原逻辑 fail closed；未知 DMA 继续保留 SHM 到 OS 死亡。身份、device 或长度错误的 Success/AlreadyFreed 不进入取消分支，即使进程已死也判协议失败。超时、其他 worker 错误以及 30 秒迁移总时限仍能使整轮失败。

死亡后该 worker 剩余计划项在 reserve/RPC 之前取消，不再对已观察死亡的 PID 发起 CUDA RPC；等待 SHM 后也重新检查死亡。H2D 对已死目标只回收已经完成且属于本消费路径的 SHM；未完成 backend producer 持有的页保留至其完成或迁移排空后的清理。

## 生命周期边界

失效 D2H reservation 从未 complete/publish，因此不会有合法 backend reader。OS 确认死亡后释放这一 reservation 不影响同一 PID 先前已成功、可能正在被后端读取的其他 reservation。那些 copy worker 继续持有并完成自己的操作。

整个迁移仍由 `run_checked` 排空所有 tracked async/blocking worker 后返回。当前 Hybrid scheduler 在该过程持有进程列表写锁；daemon 的整进程残余清理必须先取得同一锁，因此不能在迁移 worker 未排空时批量回收。没有新增提前 `release_process_residual` 调用。此说明只覆盖已审查的 Hybrid 调用路径，不能外推到所有独立 manager 调用。

外部实验检查器仍须单独检查应用退出码、完整数值/模型状态、未完成任务、原 CUDA 故障、后续 DMA 授权与逐个迁移结果。一个已死应用导致迁移取消，不足以让应用实验通过。

## 新观测

- `migration_response_failure`：原始 reason、quiescent、PID/device/allocation、cycle、时间和 copy_success=false。
- `migration_process_exit_cancelled`：同一 identity、OS-death 观察时间、rpc_submitted、source/destination、copy_success=false、data_ready=false。
- `migration_cancelled`：同一操作的 no-copy 终态，bytes=0、success=false。未提交的后续条目没有 migration_start/duration；不能伪造起点。
- `gpu_space_token`：明确 Copied / AlreadyFreed / ProcessExited、释放的计划字节数；ProcessExited 永远不是复制字节。
- `migration_workers_drained`：cycle、active_workers=0、时间，位于 run_checked 最终排空之后。
- sidecar `migration_cuda_failure`：精确 stage、数值码/名称、PID/tid、device/allocation、方向及 last_selected_context。后者是该线程最后成功选择的上下文，不在 CUDA 失败后额外查询当前上下文。copy submit、event record/sync/destroy、context select/retain、drain、eviction unmap/release 均覆盖。

## CPU 测试与构建证据

本轮新增 6 项 CPU 测试：真实 CPU 子进程在 Failure 等待期间保留不可读 SHM，死亡后才允许回收；live 超时和错身份 ACK 不得取消；实际 D2H worker 对死 PID 不发 RPC 且容量精确；重复条目不能双计容量；一个死 owner 的 false-ready 不妨碍另一 owner 的完整后端字节往返；dead H2D 不能回收尚由 backend producer 持有的页。

统一构建 `20261024-035159-533525` 成功，实际 `migration-unit.log` 为 **35/35 PASS**（此前 29 项加本轮 6 项），sidecar streaming 两项测试也通过。源码快照为 `source-dead-owner-fixed`，三个变更文件为 `execution.rs`、`sidecar/memory/streaming.rs`、`sidecar/memory/mod.rs`，哈希见 `dead-owner-cancellation-source-freeze.json`，`git diff --check` 通过。本代理只实施源码/CPU证据工作；构建、GPU 和 daemon 操作由根代理统一执行。

| 新 GPU cohort | 原始结果与独立顺序门 | 覆盖范围 |
|---|---|---|
| 035700 W10240 pilot | PASS / PASS_ORDERED_EVIDENCE | 370 个成功 transfer；未触发终端取消，也无后端 copy |
| 035903 W12288 gate | PASS / PASS_ORDERED_EVIDENCE | 真实 HostMem/Storage 多层迁移；未触发终端取消 |
| 040544 W10240 tuning | source PASS；terminal PASS_OS_DEAD_NO_COPY；backend PASS_ORDERED_EVIDENCE | 一项已提交 D2H Failure 后 OS-dead 取消，加一项未提交取消；另一 PID 继续完成 |

前两轮没有触发退出取消这一事实保持不变；第三轮为新增实际覆盖，不追认前两轮曾测试该分支。旧 storage 结果与后续独立适配报告分开保存。
