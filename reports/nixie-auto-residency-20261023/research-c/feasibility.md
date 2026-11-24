# Research C：Hybrid 可行性审计

本文件是源码审计与离线容量计算，不是 Hybrid 运行结果。`offline_group_capacity.csv` 的输入来自真实进程快照，但分组是离线假设；快照跨进程非原子，也不预测后续新增分配。

当前 daemon 的 `ActiveClientState` 仅保存一个 PID；迁移规划器依据这个单活跃进程选择可迁出的对象。直接减少 Disable 调用会让仍在运行的进程成为迁移候选，不能沿用现有正确性假设。

`intercept_launch.rs` 先取得运行许可，再调用实际 CUDA 运行时函数。许可函数返回后锁已释放，源码存在 Disable 与提交之间可能交错的窗口。`schedule/mod.rs` 的 capture 路径还带有 unsound TODO，CUDA 同步错误只记录警告。这些是源码审计发现，并不等于本轮观察到数据损坏。

因此，本轮没有开启多活跃进程的 Hybrid 模式，也没有将 Native 双进程吞吐优势写成 Nixie Hybrid 收益。下一实现单元需要：

1. 按 GPU 管理 active set 与 generation，实际提交持有可追踪的许可；Disable 关闭新提交后等待旧提交退出并确认 CUDA 同步成功。
2. 迁移前停止并确认整个 victim active group；失败时保持暂停并回滚，禁止带残留 off-GPU handle 的进程恢复。
3. 在同一代元数据上预留整个 group 的 managed residency 与待分配量；保留物理空闲安全余量，不能用跨进程 status 相加作为原子准入依据。
4. 先做无迁移、低压力的 spatial 组正确性，再测试 group 切换与迁移；保留相同时间片的 temporal 对照。
5. 用设备时间线确认真正重叠的内核执行，报告交互尾延迟、批处理吞吐与饥饿情况；CPU Enable 重叠只能证明许可重叠。

本阶段结果：容量上存在可共同驻留的候选组合；实际 Hybrid 调度、安全性和性能收益均仍未验证。
