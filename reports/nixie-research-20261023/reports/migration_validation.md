# GPU–SHM–HostMem 数据完整性（MEASURED，诊断触发）

共13组正向诊断全部通过，其中7组每方向32MiB，6组将一个任务的全部受管缓冲区搬出并恢复。默认daemon单独测试并明确拒绝GPU源prefetch；只有NIXIE_DIAGNOSTIC_EVICTION=1时允许有界诊断路径。没有把这些操作计作原版自动压力迁移。

完整驻留往返：逻辑WSS均128MiB，few-large每轮受管162MiB（10个物理句柄），many-small每轮150MiB（66个物理句柄），各3轮。PyTorch缓存、随机状态及校验临时空间会进入受管分配，因此受管量大于逻辑WSS。两个模式实际迁移量不相同，不能直接把耗时差解释为分配模式净收益。

每轮证据链：先完成全WSS计算/校验→进入无CUDA操作的HOLD→确认inactive并同步Disable→GPU->SHM后GPU驻留降为0→SHM->HostMem后HostMem有非零数据→HostMem->SHM后HostMem归零→SHM->GPU后GPU驻留恢复精确原值→确认成功H2D事件→release→最终min/max及float64完整checksum一致→exit0。

每个完整案例最终检查33,554,432个FP32元素；few-large8个逻辑张量，many-small128个。真正的活动数据包含在全体受管缓冲区中，因此此验证覆盖活动WSS，而非仅迁移空闲allocator cache。

| 模式 | 方向 | N（运行数） | 每轮实际MiB | 控制往返中位数ms |
| --- | --- | --- | --- | --- |
| few-large | gpu->shm | 3 | 162.0 | 31.949 |
| few-large | shm->hostmem | 3 | 162.0 | 186.856 |
| few-large | hostmem->shm | 3 | 162.0 | 31.572 |
| few-large | shm->gpu | 3 | 162.0 | 36.106 |
| many-small | gpu->shm | 3 | 150.0 | 66.16 |
| many-small | shm->hostmem | 3 | 150.0 | 176.948 |
| many-small | hostmem->shm | 3 | 150.0 | 28.712 |
| many-small | shm->gpu | 3 | 150.0 | 77.028 |


控制往返包含CLI进程、RPC、同步及日志写入，不是纯DMA延迟。migration_metrics.csv另有逐缓冲区CLOCK_MONOTONIC起止、实际bytes、句柄和带宽；并行缓冲区的duration和不能当作整个阶段耗时。N=3仅作pilot，不报告P99或论文性能结论。

代表性原始目录：runs/20261023-021356-169854-diagnostic-full-residency-few-large-r1/，runs/20261023-021431-660781-diagnostic-full-residency-many-small-r1/。其before/after-*状态、control-events.jsonl、daemon.trace.log、task1.log、results.json、events.jsonl互相校验。成功判定要求四个方向的正字节成功事件、无失败copy、驻留闭环及最终正确性；CLI退出0和“Data migration completed”汇总行均不能单独作为成功证据。

本轮证明当前WSL/驱动能完成此规模的真实GPU↔SHM↔HostMem搬运；未验证Disk回退、物理超额分配、任意kernel安全抢占、原版自动evict/restore，或论文规模的Temporal Multiplexing。
