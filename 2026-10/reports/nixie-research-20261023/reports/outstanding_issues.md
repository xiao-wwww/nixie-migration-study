# 未解决问题与下一步

1. 自动迁移压力仍未建立。g:限额是每进程逻辑申请上限；realtime_migrate_task读NVML物理free。当前安全工作集无需自动搬出。下一轮先在隔离实验分支设计单独的aggregate residency budget/admission，与原有logical cap严格分开，在不耗尽物理显存的情况下触发原有自动调度迁移；或在有授权和空闲配额的原生Linux服务器验证。没有服务器授权/连接信息，不会自行占用共享GPU。
2. 零字节迁移曾挂起：旧构建P768单任务ready60s超时、status DeadlineExceeded；GPU/RAM充足。提前返回修补后768单/双通过；尚未证明具体通道关闭/竞态根因。需独立可重复并发回归定位，避免把一次恢复当成彻底解决所有迁移死锁。
3. 原版migration task忽略部分worker/RPC结果，汇总completed不可靠。新增日志与诊断beforeEnable保护减少误判，但没有完整重构为Result传播。CLI prefetch本来就可能吞服务端错误并exit0；本轮以事件、驻留和checksum联合判定。
4. SHM CString/errno已修复；O_CREAT没有O_EXCL、attach仍ftruncate、at_offset加法边界等仍待独立修复。历史deleted-SHM事件的根因不能归因于CString缺陷。
5. Gate1框架已可用，但allocation精确create/free生命周期、可信热度信号、device实际kernel时间线未齐备。ResearchA目前仅同逻辑WSS的few-large/many-small原始trace；尚无热度预测、cost model或策略优化。校验临时空间和Python对象数是混杂因素。
6. Gate4/B/C暂不开始性能或优化结论。先完成真实自动压力迁移、>=5轮固定输入基线、交互/吞吐混合工作负载、公平性与分布，再分别实现和消融。不会将diagnostic-forced数据当原版系统性能。
7. WSL能力边界仍需逐API验证。本轮小规模迁移成功不等于完整UVM、任意pinned容量或NVML功能均支持。[NVIDIA官方WSL指南](https://docs.nvidia.com/cuda/archive/13.1.2/wsl-user-guide/index.html)有相应限制说明。
