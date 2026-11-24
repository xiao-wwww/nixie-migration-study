# Autograd 单线程范围与协议核验适配

2026-10-24；只读代码/官方文档检查，未执行 GPU 工作。

## 单线程 backward 的版本依据

本机 Torch 2.9.1 的 `torch/autograd/grad_mode.py:307` 将 `set_multithreading_enabled(False)` 写入当前线程的 autograd TLS；2.9 官方文档也将此开关限定为线程局部的 backward 控制，不适用于 forward AD。[PyTorch 2.9 API](https://docs.pytorch.org/docs/2.9/generated/torch.autograd.grad_mode.set_multithreading_enabled.html)

对照固定版本源代码：`Engine::ready_queue`（1417–1433）在 multithreading disabled 时把所有 device 的任务路由到该 GraphTask 的 CPU ready queue；普通非重入 `execute_with_graph_task` 路径（1298–1330）由调用线程驱动这个队列。因此，显式在主调用线程关闭开关，是普通 MLP backward 遵循当前单主机提交线程限制的合理配置，需要实际 TID/拒绝日志验证。[PyTorch v2.9.1 engine.cpp](https://raw.githubusercontent.com/pytorch/pytorch/v2.9.1/torch/csrc/autograd/engine.cpp)

这不是任意训练单线程化的保证：同一源代码在深度重入超过 `max_recursion_depth_` 时转入线程池（1339–1342）；独立 Python 线程、用户扩展后台线程也不由此 TLS 设置统一控制。应在 Native 和 Nixie 两侧使用相同开关、声明 eager 普通非重入训练的配置范围，并保留默认模式失败的证据。`torch.set_num_threads(1)` 与 `set_num_interop_threads(1)` 不应冒充该 autograd 开关。

## 旧协议验证器的最小可维护适配

旧 `validate_hybrid.py::validate` 前半部强制 taskN、完整 pointwise WSS、固定 iterations 和旧 metadata schema；不能为真实应用伪造 `integrity` 或 `iterations=500` 绕过这些条件。

可在新 cohort 中提取独立纯函数：

`validate_protocol(events, sidecar_records, completed_by_pid, backend, budget_bytes, max_active, measurement_start_ns, measurement_end_ns, require_migration, require_two_active)`。

抽取范围为 `begins={};ends={}` 至协议事件循环及尾部 require_migration/require_two_active 检查。保留 `prove_ack`、Stop token/epoch、candidate admission、active-set conservation、migration_start 和 cancellation 的现有条件。返回 errors、proof_counts、migration bytes、admission count 和 CPU permission duration，函数不修改输入文件。

新的真实应用适配层独立处理：

1. 命令退出码与 result.success、训练步数/有效样本、LLM 请求数/唯一 ID、完整 token/数值/参数与优化器状态比较；只有这些都通过才能填入 `completed_by_pid`。
2. 从真实 `complete` 事件取 PID 与 `monotonic_ns`，不能从 launcher PID 或用户预期 PID 推测。OS-dead 例外仍要求事件前已成功完整完成。
3. 后端、预算、active limit 来自本轮冻结配置；测量区间来自 GO 与最后完成。sidecar events 从实际应用日志读取，daemon events 使用仅覆盖本轮的 offset 切片，避免上次运行混入。
4. 单独调用 `validate_cublas_trace.py` 对真实 wrapper 区间、forward 库、同线程/context 和 quiesce_end 排空做检查。协议 PASS 不替代 cuBLAS 入口覆盖 PASS，也不替代应用结果 PASS。
5. 若要求真实应用状态迁移，额外验证本应用 PID 的正字节双向复制与 tensor storage/managed handle 交集；旧协议函数仅检查复制发生的安全顺序，不证明复制的变量含义。

## 新独立 cuBLAS 核验器

`scripts/validate_cublas_trace.py` 默认只读顶层 `*.log` 并向 stdout 输出报告；可用 `--log` 选择证据，`--field-map` 显式映射真实事件字段。输入 SHA-256 进入报告。每 PID+call_id 必须唯一匹配 enter/exit、status=0，forward 地址和真实 cuBLAS/cuBLASLt 路径必需；每 PID 限一个成功提交 TID/context；成功 quiesce_end 不得落在任何已取得 permit 的 cuBLAS 调用区间内。失败或不完整 JSON 不会静默忽略。

该检查依赖日志语义：enter 必须在 permit 获得后，exit 必须在真实函数返回后且 permit 释放前。它证明记录中的 host 临界区顺序，不证明设备 kernel interval，也不证明所有库入口都已覆盖。只有独立显式负例才可通过 `--allow-reject-status` 放行预期拒绝状态。

核验器已对齐新候选 schema：`symbol`、Linux 数字 `tid`、实时 `context`、`primary_context`、`primary_context_verified`、`context_query_success`、`forward_path`、`forward_address`；Hybrid 调用必须有匹配的 primary-context 检查。

CPU 合成证据测试 `scripts/test_cublas_trace_validator.py` 已执行 17 项，全部通过；包括早到同步 ACK、缺失/重复调用、错误 forward、第二主机线程、错误或未验证 context、非零/布尔 status、损坏 JSON、缺失覆盖与字段适配，均验证输入不被修改。实际 GPU 运行核验由主执行器进行，本设计审阅任务未执行 GPU。

## 已落地的纯协议接口

新 cohort 的 `scripts/validate_hybrid.py` 已实际抽出 `validate_protocol` 并由旧 `validate` 调用；原有 18 项证据测试保持通过。`validate_real_app_protocol` 接口为：

`validate_real_app_protocol(daemon_events=..., task_records_by_pid={pid: list_of_records_or_raw_log_text}, completed_by_pid={pid: actual_complete_event}, backend='nixie', budget_bytes=..., max_active=..., measurement_start_ns=..., measurement_end_ns=..., require_migration=False, require_two_active=False, require_migration_pids=())`。

适配器要求成功完成事件与其原始日志记录一致；额外 `require_migration_pids` 对指定应用 PID 检查正字节、匹配完成的双向迁移。返回报告不写文件，不读取旧 arithmetic metadata、不伪造完整性。应用数值与最终状态比较依然是调用方独立责任。

审阅发现旧协议检查未把 migration_start/end 成对匹配，也未排除 DMA 未完成便 Enable。为保留旧入口行为，严格的 `validate_migration_completion` 仅在新真实应用适配器中启用：按 PID+allocation_id+方向匹配、核验完成时间/状态/字节数、拒绝未完成复制时 Enable 和结尾未完成迁移。`test_real_app_protocol_adapter.py` 的 12 项 CPU 测试覆盖缺失完成、重复开始、提前 Enable、错误迁移 PID、伪造或失败 complete 等情况。联合 18+17+12=47 项 CPU 测试通过（0.040 s）；这属于核验器回归，不是 47 轮 GPU 实验。
