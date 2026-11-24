# W12288 HostMem 修复后新失败：backend-ready 独立归因

本报告对应 `capacity-runs/20261024-032531-013599-hybrid-hostfix-gate-w12288-s20-n2`，daemon `20261024-032529-872123-baseline`。只读分析，不修改该失败运行或 Rust。它与前两次 RAM 安全取消不同。

## 原始结果

source `FAIL`，控制器后续以 KeyboardInterrupt 取消停滞运行，两训练退出码均 -15；train0 完成1步、train1完成3步。两进程均曾完成首个优化步、记录模型/梯度/Adam清单并释放首步 hold，但没有完整最终数值结果。

控制器最小 MemAvailable 为 2,662,178,816 B，独立 sampler 为 2,685,255,680 B；独立 GPU free 最小 2,012,217,344 B。它们均高于固定安全线，不能再归因“主机内存不足”。daemon 在 03:25:48.398 报 `Unexpected backend-ready buffer`，pid787418、generation1、allocation6、128MiB，随后 active set 保持空并拒绝继续运行。

## 同一 allocation 的时序证据

| 事件 | monotonic_ns |
|---|---:|
| GPU→SHM start | 287466122781479 |
| SHM→HostMem 尝试 start | 287466122798421 |
| GPU→SHM success end | 287466143091268 |
| SHM→Storage success end（HostMem不足后 fallback） | 287466269251761 |
| scheduler migration task end / fail closed | 287467058162167 / 287467058208163 |

对应日志 `daemon.stdout.log` 的结构化记录及811–825行附近错误。SHM→backend 的 start 事件在获取源块之前记录；上述时间只证明后端路径提前进入，**不单独证明某个字节已提前读坏**，因为实际存储线程可能排队。最终数值未完成，实际数据损坏是否发生仍未测。

## 源码上的两个问题

1. `shm_to_backend_transfer` 初始扫描直接调用 `shm_to_backend_transfer_inner`，后者 `get_buffer` 只检查 bookkeeping 中是否有 entry。D2H 预留会立即将 entry 放入表，`incomplete` 仍为 true；因此该扫描可把“地址已预留”误认为“D2H已确认完成”，存在缺少有效数据就绪门的可达竞态。
2. 初始扫描已经搬走的项没有加入随后才初始化的 `evicted_history`。该项 D2H success 通知在队列中稍后到达时，不在 pending map，也不在 history，于是触发本次 unexpected 错误。只忽略这条错误或补 history，不能修复问题1。

更保守的修复边界：从同一个不可变迁移计划提取本轮将从 GPU 搬出的完整 BufferId 集合；这些项初始一律等有效 D2H readiness，不能靠SHM存在性进入后端。只允许原来已在SHM、无需本轮D2H的项走初始同步搬移，并记录已处理身份。取消通知必须移除等待而不进行复制。未知身份仍须失败关闭。

仅增加 `incomplete == false` 的检查也要考虑旧 guard 在失败路径先 drop、再 release 的窗口：旧Drop无条件清 incomplete，不能把它直接当成功标志。ready消息本身携带的成功/取消语义应保留；不能全局改get_buffer导致合法“Success已发送、guard尚未析构”的消费被误判缺源。

## 必须覆盖的回归

- D2H预留存在但未确认时，后端不能读取/释放该源；测试用受控guard和屏障，不依赖偶然线程调度。
- 本轮D2H已完成但通知晚到初始扫描后的合法竞态：只有一次后端复制，数据精确一致。
- 本轮D2H取消/AlreadyFreed/失败的条目不产生后端有效数据。
- 未计划身份仍FAIL；已认领的并行copy仍由JoinSet收尾，失败后不能释放仍在使用的SHM块。

修复由退出/迁移子任务负责；本报告只提出独立要求。W10240通过不能替代该较大后端路径验证；新修复后必须新运行，保留本FAIL。
