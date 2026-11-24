# W12288 多层迁移 readiness 竞态：修复与实际验证

当前结论：修复已通过统一 CPU 测试与 release 构建，新 W12288 门控 `035903-841338` 的真实多层迁移、数值和独立顺序检查均通过（2,462 个成功迁移操作，0 顺序 issue、0 unmeasured）。下文原始失败用于归因并保持 FAIL，后续通过记录见验证段。退出取消分支的实际 GPU 触发另见 `dead-owner-transfer-cancellation.md`。

原失败：`capacity-runs/20261024-032531-013599-hybrid-hostfix-gate-w12288-s20-n2`。此前 W10240 HostMem 修复门控通过；本轮 W12288 出现 `Unexpected backend-ready buffer`，迁移进入 fail-closed，根执行代理随后停止该控制器并保留完整失败运行。不能把本轮记为容量收益或数值正确性成功。

## 日志能证明什么

PID 787418、allocation `6<1>` 的同一段记录如下（CLOCK_MONOTONIC）：

| 事件 | monotonic_ns |
|---|---:|
| GPU → SHM begin | 287466122781479 |
| SHM → backend begin（预定 HostMem） | 287466122798421 |
| GPU → SHM 成功 end | 287466143091268 |
| SHM → Storage 成功 end（HostMem 回退） | 287466269251761 |
| migration_task end | 287467058162167 |
| hybrid_failure | 287467058208163 |

后端路径 begin 在 D2H begin 后约 16.942 微秒，早于 D2H 成功 end 约 20.293 毫秒。旧版 begin 位于 get_buffer 之前，日志只能证明后端路径提前进入；它没有直接测量 CPU 首次读取字节的时刻。因此不能仅凭这组时间断言数据已损坏。源码审计确认 early-read 竞态可达，且后续迟到通知触发误报的机制与原错误吻合。

## 两个相连的缺陷

1. `shm_to_backend_transfer` 初始扫描把 SHM 中存在的 entry 当作已有完成数据，而 D2H 在实际拷贝前就 reserve 并发布 entry。`get_buffer` 不检查 incomplete。初始扫描因此可能读正在填入的 SHM。
2. 初始扫描成功完成的条目没有加入 evicted_history。对应 D2H readiness 若晚于该扫描到达，会被判为 unexpected，而不是识别为已处理。

只增加 history 会掩盖第一项。仅检查 incomplete 也不足：旧 guard 的 Drop 无条件清除 incomplete，失败/取消/异常时可能短暂把无效数据标成完成。空间回收扫描同样可能受到这一点影响。

## 已实施修复

- 从本次不可变 out_from_gpu 计划收集完整 BufferId 集合。初始后端扫描遇到这些 ID 一律进入 pending，不以 entry 存在或 producer 已运行过作为许可；只有 valid=true 的 readiness 通知才推进计划内后端复制。
- SHM transfer guard 现在要求成功 producer 显式调用 complete。普通 Drop 不清除 incomplete，失败/AlreadyFreed/异常不能自动产生有效数据。失败数据保留为不可读；原不确定 DMA 路径仍等待 OS 确认死亡，不以取消或超时释放正在使用的字节。
- 完整 D2H Success ACK 后记录生产 end，再完成发布，最后发送空间 token 与 out-ready。HostMem/Storage → SHM 只有完整读取成功才记录 end、完成发布并发送 in-ready。
- consumer 通过 `get_completed_buffer` 的 Acquire 检查读取。后端 copy begin 移到确认完成源之后、实际读取之前；缺源/未完成源探测不是 copy attempt。该日志变更只用于新 cohort，旧 begin 与失败结果不删不改。
- 初始既有 SHM 的成功后端复制加入 history，迟到通知不会二次复制或触发伪错误。并行 copy 原有 claim-before-spawn 和 drain-on-cancel 保持。
- 发布用 Release、读取及空间回收检查用 Acquire。失败 Drop 留在 incomplete 状态，不再存在“Drop 即成功”的可见窗口。

## 可独立检查的观测

每个 MigrationAudit 分配 daemon 内递增 `migration_cycle_id`，附在 migration_start/end/cancelled。每次 SHM reserve 分配独立 `reservation_id`，保存在 entry 和 guard，跨迁移 cycle 的已有 SHM 继续引用原 reservation。

新增 `shm_reserve`、`shm_ready_publish`、`shm_ready_acquire` 记录 PID/device/allocation_id（含 generation）、planned_bytes、reservation_id、migration_cycle_id、producer 或 consumer 和 monotonic_ns。publish 的记录发生在 Release-store 使数据可见之前；consumer 在 Acquire 成功后记录 acquire，再记录 copy begin。这使独立 checker 能核对成功 producer end → publish → acquire → consumer begin。它不能替代 CUDA 成功响应、字节对比或 GPU 设备端追踪。

旧 trace 无 reservation/publish 时保留 UNMEASURED；同 BufferId 在不同 cycle 不能用任意最近 end 自动拼接成功。独立 checker 由另一代理实现并审查，不由修复代码自行宣布正确。

## CPU 反例与实际验证

新增 5 个 Rust 测试：持有 D2H guard 不得被后端读取；D2H 在 worker 启动前已完成仍须等待其 readiness；失败 Drop 与 cancelled 通知不发布/不复制；初始既有 SHM 成功后迟到 ready 只处理一次且不误报；HostMem 和 Storage 两类 producer 的 ready 对应完整可读字节。前两项及最后一项有参数化分支，所有数据都使用真实 SHM/HostMem/临时文件，但没有 GPU。

该 readiness 修复只修改 `execution.rs` 和 `shm_buffer.rs`，此前 HostMem/Storage/退出修复保持。测试与 release 构建由根代理统一执行，结果如下。旧失败路径用于反例和归因，不追认成成功；成功门控也不等于穷尽所有并发路径。

首轮统一测试构建 `20261024-033652-861943` 因两处新增测试 loop 绑定缺少 mut 而编译失败，原失败记录保留；仅测试绑定已修正后重新冻结，没有借此改动运行逻辑。

随后统一构建 `20261024-033810-057390` 成功，migration CPU suite 29/29 通过（包含上述 5 项新测试），release 二进制和 source diff 哈希已由根代理封存。新 W10240 门控 `20261024-034034-776773-hybrid-backend-ready-gate-w10240-s20-n2` 仍整体 FAIL：它在一个应用退出期间遇到 D2H CUDA_ERROR_DEINITIALIZED，进入既有 fail-closed 路径；此轮没有复现旧 unexpected-ready 报错。独立 backend-order 检查器对 343 个已完成 transfer、166 个已完成 consumer 没有发现顺序问题，但一个没有终态的 D2H 导致结论为 UNMEASURED，不能改成 PASS。新退出阶段修复另见 `dead-owner-transfer-cancellation.md`，旧失败原样保留。

合并退出取消修复后的新 W12288 门控 `20261024-035903-841338-hybrid-terminal-d2h-gate-w12288-s20-n2` 已完成，原始 results=PASS，独立 backend-order=PASS_ORDERED_EVIDENCE、0 issues、0 unmeasured。该轮覆盖 2,462 个成功迁移操作、1,239 次生产发布和 1,223 个消费配对；其中 GPU→SHM 发布 840，SHM→backend 消费 413，HostMem→SHM 发布 54，Storage→SHM 发布 345，并有 113 次 HostMem 不足转 Storage。这些是重复迁移操作计数，不是独立 allocation 数或显存容量收益。

两任务均完成 32 步和最终完整状态/数值记录，约在到达后 149.82 秒、159.33 秒记录 complete。训练结束后评估/状态导出仍发生调度和迁移，不能把最后 optimizer_step 当作应用完成，也不能把这些退出前开销纳入稳态训练吞吐。该轮 terminal cancellation 未触发；较大负载的成功路径与多层 ready 顺序已有 GPU 观测，死亡 Failure 取消分支仍须单独报告覆盖情况。

## 后续独立边界审查

进一步追踪调用者后，确认当前 Hybrid 入口有额外的生命周期保护：scheduler 在约 980 行取得 self.list.write()，跨两次可能的 perform_migration/run_checked/drain，一直到约 987 行才 drop(control)；daemon 的 OS-dead 回调先等待同一个 list 写锁并删除进程，然后才 release_process_residual。因此 Hybrid 正常入口的退出清理被阻挡到 worker 排空，不能仅从 SHM manager 的局部实现声称该竞争在本 cohort 可达。独立审查者复核了这一锁序；此前提出的可达性怀疑已撤回。

这是当前调用路径的锁保护，SHM manager 自身的 Arc 块列表并不是独立的 free-list 生命周期锁。普通 GPU 调度、诊断和 GPU prefetch 也持 list 写锁；非 GPU local prefetch 分支未持有相同长生命周期 guard，且当前 Hybrid 模式明确禁止这些 prefetch。不能把本实验的已审边界外推为所有未来独立 manager 调用均安全。没有为这一边界擅自增加新协议。
