# 服务器 checkpoint1 接续记录

读取时间：2026-10-24，Asia/Shanghai。来源为项目聊天 [服务器checkpoint1](chatgpt-conversation://6adb90c7-d2c8-83ee-a070-eeef49787c85) 的用户粘贴终端记录；导出保存在 `thread-export.json`。相关服务器聊天包含同一轮记录，不能重复计为独立实验。

工具返回的助手答复仅是内容引用占位，附件列表为空。因此没有读到该聊天生成的 Markdown、Word 或证据 ZIP；本轮也没有取得服务器原始 `.nsys-rep` / `.sqlite`、CUDA 探针源码和启动脚本。没有建立或声称已建立服务器连接。

## 可采纳的新证据

- 2026-10-24 00:49 附近一轮 profiling：两客户端 2325547 / 2325548 均 READY、DONE，结果均为 6；MPS server 2325563 的日志分别标记 ACTIVE。
- Nsight Systems 2024.6.2.225；同一次 `g1_mps_profile` 导出中有 `process_a`、`process_b` 各六条 kernel，设备显示 RTX 5090。两类 kernel 的设备区间重叠可以从粘贴数据直接计算。
- 重叠区间并集为 82,447,876 ns；任一 kernel 活动并集为 82,450,084 ns；比值约 99.9973%。这是该小型探针、该设备 trace 的区间口径，既不是整个程序的重叠占比，也不是 SM 利用率。
- 两类名字均显示 Context 1 / Stream 7。名字提供了区分线索，不能仅凭这两个编号反推客户端 PID。原始源码、PID/correlation 映射仍待核对。
- 五轮未插桩整段耗时：无 MPS 中位数 405.985 ms，MPS 300.356 ms，描述性缩短 26.02%。样本波动大，时间窗口源码未取得；不作为显著性或 Nixie 性能结论。被 profile 的 347.887 ms 单列，不并入五轮。
- 较早 MPS 日志关联 UUID `GPU-dea28c86-97e0-97f5-5002-5dcdf1ab978b`，客户端与 server 正常退出。profile 内逻辑 device 0 与物理 GPU 1 的映射尚未独立核对。

## 更新后的实验顺序

1. 现有证据允许把服务器 Native+MPS 小探针标为 **OBSERVED_IN_USER_PASTED_TRACE**。原件复核与可重复性为独立待办；不再把整个项目表述为“从未见到任何设备活动”。
2. 当前 WSL 的 CUDA activity 仍为 **UNMEASURED**；服务器正对照不能修复 WSL CUPTI 错误，也不能补齐 WSL Hybrid 的 trace。
3. 服务器后续最小对照为同一冻结探针、同一会话的无 MPS / MPS / MPS+Nixie 无迁移 / MPS+Nixie 受控迁移。先证明 API、VMM handle、context 同步范围兼容，再扩展真实应用。
4. 用户本轮选择先完成 WSL；以上服务器项均为 **PLANNED**，没有远程执行。真实物理压力和强基线未齐备前，G4 保持 INCONCLUSIVE。

可复算数据和图：`../analysis/server_checkpoint1_kernel_intervals.csv`、`../analysis/server_checkpoint1_analysis.json`、`../analysis/server_checkpoint1_timeline.png`。脚本为 `../scripts/analyze_g1.py`，从保存的聊天数据解析，不手填设备曲线。
