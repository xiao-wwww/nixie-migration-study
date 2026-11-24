# G1：执行机制与设备证据

状态：**PARTIAL**。WSL host/protocol 证据通过；WSL 设备活动 UNMEASURED；服务器 Native+MPS 有用户粘贴 trace 观察，尚非本轮原件独立复现。

| 条件 | 当前证据 | 状态 |
|---|---|---|
| WSL 普通 daemon/注册/清理 | 60 轮三任务、全部退出 0、最终 0 clients | MEASURED |
| WSL 受控 Hybrid/Temporal | admission、全组 Stop、同步确认、正字节迁移、全量正确性 | MEASURED，限定 v3 支持集合 |
| WSL kernel 活动 | 旧六份 trace 零 CUDA activity；原生 CUPTI 两次返回错误 2 | UNMEASURED |
| WSL MPS | 当前工具路径无 control/server，未配置 | NOT_RUN_CURRENT_ENVIRONMENT |
| 服务器 Native+MPS 小探针 | 同会话 12 kernel、两 ACTIVE client、两个 result=6 | OBSERVED_IN_USER_PASTED_TRACE |
| 服务器无 MPS | 五轮整段耗时；没有收到对应设备 trace | 时间 MEASURED_BY_USER；活动 UNMEASURED |
| 服务器 MPS+Nixie，无迁移/迁移 | 未取得这两种组合的运行证据 | NOT_RUN |

“两个许可”“两个注册进程”“两个 CUDA kernel 活动区间相交”是不同层次。MPS 小探针的区间重叠也不自动提供任意长 kernel 的同一时刻 SM 共驻证明。详见 [服务器证据来源与计算](server-checkpoint1/README.md)。

服务器记录包含 Nsight Systems 2024.6.2.225 和 RTX 5090。较早 server 日志含 CUDA MPS 12080、driver 570。它与 WSL 的 driver 610.74 / PyTorch cu128 不是同一环境，统计不合并。原始 `.nsys-rep`、SQLite、源码、设备映射和启动脚本仍待获取；当前没有猜测 SSH 或进行远程操作。

WSL 的错误不能归咎为已确认权限原因，也不能写成 WSL/Blackwell 普遍不支持 CUDA tracing。记录状态仅是现有工具链采集失败。此次源代码和二进制未变，不重复把历史 CUPTI 失败计为新试验。

执行覆盖审计见 [API 与基线](inventory/api-and-baseline-audit.md)。ATen pointwise/runtime 路径与 cuBLAS 动态 driver 路径不能互借通过结论。
