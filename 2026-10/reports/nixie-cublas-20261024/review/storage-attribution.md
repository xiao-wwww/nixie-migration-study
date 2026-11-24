# 真实应用 storage 迁移归因

新 `scripts/validate_app_storage.py` 只读原始日志，按 PID、allocation generation、地址区间和单调时间建立归因。`validate_folder(run_dir)` 返回报告；`validate_storage_records(task_records_by_pid, daemon_events)` 是不改输入的纯函数。CLI 默认读取 `llm.log`、`train.log`、`daemon.trace.log`，`--task-log` 可指定其它任务日志，`--output` 只创建新报告。

核验规则：manifest 必须先于迁移开始，成功配对的迁移必须在该 storage 生命周期与 allocation generation 有效期内完成。较新重叠 mapping 会使旧 mapping 保守失效；显式 `storage_invalidate` 截止旧 tensor 生命周期。完整 handle 复制仅归因到与 storage 相交的那一段，多 handle 的碎片可以在同一 storage 生命周期内合并；不同生命周期不能合并。部分 handle 复制缺少偏移信息时，不凭正字节数猜测搬移的是哪些 tensor 字节。

报告逐 PID / storage name / 生命周期 / 方向列出匹配复制、覆盖区间和完整性。`PASS` 的强标准是所有记录到的模型参数名，以及训练中所有记录到的 CUDA optimizer-state 名，都至少有一个有效生命周期实现完整双向覆盖。若只有部分参数达到，报告会明确列出已证实与未证实名称；辅助字段 `all_apps_have_some_parameter_and_required_optimizer_state_fully_bidirectional` 仅表示每应用至少某个真实状态 storage 双向覆盖，不等于整个模型或优化器已迁移。零迁移或覆盖不足为 `INCONCLUSIVE`，破损/矛盾/未配对证据为 `FAIL`。不声明 KV cache、梯度、buffer、CPU 优化器状态或任意应用状态的完整覆盖。

14 项 CPU 合成证据测试通过，覆盖分片 storage、地址重用、allocation generation 变化、新观测、显式失效、不同生命周期混用、过早/过晚迁移、部分 handle 偏移未知和未匹配结束。未执行 GPU 工作。

首轮真实 cap112 结果：`20261024-020735-857615-nixie-seed20` 的 41 次正字节成功配对复制，全部属于 LLM PID 541557 的 `6<1>` 和训练 PID 541570 的 `2<1>`，二者都是 33,554,432 字节的 allocation。前者 D2H 11 次、H2D 10 次；后者各 10 次。它们与已记录 parameter/optimizer storage 没有交集，状态归因操作数为 0。因此 storage 核验结果为 `INCONCLUSIVE`，已保存该 run 的 `application-storage-validation.json`。

这不推翻应用数值/状态相同或协议迁移正确的结果；它说明此次预算下观测到的迁移尚未覆盖记录的模型参数或 Adam 状态。后续如果进一步收紧预算，应重新按真实日志归因，不能把进程级复制字节数直接解释成模型状态迁移。
