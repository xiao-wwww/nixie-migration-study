# 服务器 checkpoint1：本轮只读继承与应用

本轮明确继承项目聊天 [服务器checkpoint1](chatgpt-conversation://6adb90c7-d2c8-83ee-a070-eeef49787c85) 的用户粘贴终端记录，沿用旧封存导出与解析，不重计为本轮新实验。来源文件 SHA256、旧摘要与上一阶段 origins 的一致性核对见 [继承收据](../reference/server-checkpoint1-inherited.json)。[历史摘要副本](../reference/server-checkpoint1-historical-summary.md) 的时间词和 WSL UNMEASURED 是当时状态，本轮 WSL 已新增独立 CUPTI 证据。

可采纳范围：RTX5090 Native+MPS 小探针的两类 kernel 各六条，设备区间重叠并集 82,447,876 ns；任一 kernel 活动并集 82,450,084 ns。约 99.9973% 只描述该探针活动区间，既不是整段程序重叠比例，也不是 SM 利用率。原始 nsys/sqlite、探针源码、PID/correlation 映射仍未取得。

应用到本轮计划：不再把项目描述为从未观察到任何设备重叠；同时保持服务器与 WSL 来源、设备和版本隔离，WSL 的正负对照、MPS feasibility、CUPTI 与实际应用验证均独立执行。该历史结果不能补齐 WSL 的 SM 共驻证明，也不能证明 Nixie+MPS 的 VMM/同步/迁移兼容。后者仍是独立待验证强基线。

本轮没有建立或声称已有 RTX5090 服务器连接，没有新增服务器 GPU 操作。用户选择先完成 WSL 的授权范围与历史服务器记录严格区分。
