# 基线、压力扫描与测量开销

Gate0：Native单任务、Nixie A、B、A+B均完整校验通过、退出0。原始双进程日志也保存在上一轮nixie-concurrent-20261023目录；本轮新框架再次验证。新Release构建后单/双进程及768MiB工作集回归通过。

工作集扫描：128、256、512MiB的Native/Nixie单/Nixie双全部通过；768MiB Native通过，旧构建Nixie单任务超时后停止扫描。零工作迁移提前返回修补后，768MiB Nixie单/双均通过。故不得把旧失败样本删除，也不得声称一个连续无故障的原版扫描。

192MiB逻辑限额下128MiB单/双均通过；96MiB限额的128MiB申请在已分配96MiB后OutOfMemoryError、exit1，符合当前逻辑分配上限。物理显存仍有余量。这印证g:限额不是全体进程共享驻留预算；oversubscription_matrix.csv的global OSR留空。

SHM128/256/512MiB逐配置检查，HostMem固定256MiB；256和512MiB均通过矩阵及128MiB分配烟雾测试。MAX_ALLOCATION_SIZE=128MiB、既有PID try_reserve需预留256MiB，因此迁移诊断选择512MiB池，不能将配置容量当成实际迁移量。

采样开销pilot（新构建，compute工作负载，固定2秒、20ms轮询，各3轮，交错执行）：

| 采样 | N | 单次采集耗时中位数ms（先逐轮取中位数） | 应用循环iterations/s中位数 |
| --- | --- | --- | --- |
| off | 3 | 未采样 | 47.83 |
| 1s | 3 | 44.743 | 48.031 |
| 250ms | 3 | 45.353 | 47.933 |


这些短时pilot包含同步、完整校验和主机暂停，不能证明因果减速或调度公平性；命令耗时彼此并发，sum不能当CPU时间。某些短双任务出现一方仅1次迭代的明显不对称，数据原样保留；调度时间片大于短测试长度也可能解释这一现象，需后续更长、固定工作量/优先级实验验证。

正式Gate4尚未完成：没有自然压力触发的自动迁移基线，也没有kernel设备时间线或yield/evict/restore/resume全分解。不作尾延迟、吞吐收益或公平性优化结论。
