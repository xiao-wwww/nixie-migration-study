# 混合负载首个完整训练状态延迟：优先级与内存请求路径归因

两轮已完成的 Hybrid 实验都通过原数值/退出与 backend 顺序检查，但没有证明“LLM 请求服务期间同时保留两份完整训练状态”。源码与精确 trace 能解释这一结果：训练进程在首步期间发起 20 MiB 的 `YieldThenRequestSchedulingAndMem`，退出 active 集合后等待高优先级 LLM 退出；该类内存/yield 请求被现有代码明确排除在普通请求的 1500 ms aging 和空闲 Hybrid 槽位快速准入之外。第二训练进程又受实验原有“第一进程完成首个 optimizer step 后才启动”的分阶段准入约束，因而也被顺延。

这是已观察到的有限等待和政策覆盖限制。本文不把它称为数值错误、显存不足、已证明的无限饥饿或死锁；也不以延长请求窗口代替机制归因。独立的同优先级两例诊断使用另一个 runner，原日志、原 verdict、原 runner 和 Rust runtime 保持原样。

## 实验与时间证据

原始目录均在 `/home/biubiu/nixie-experiments/wsl-completion-20261024/mixed-capacity-runs/`。两例均为 W10240、32 步、seeds 20/21、q250、Hybrid max_active=2、4 GiB managed budget；LLM 为 interactive，train0/train1 为 batch。下表时间相对各自 `go.json.monotonic_ns`，不是进程创建时间。

| 项目 | `20261024-052829-705276-hybrid-w10240-s20-n2`，24 请求 | `20261024-053707-124986-hybrid-w10240-s20-n2`，48 请求 |
|---|---:|---:|
| LLM 完成请求 | 20.621708 s | 44.613500 s |
| train0 首步 ready | 21.684331 s | 46.480986 s |
| train1 首步 ready | 25.961940 s | 50.889637 s |
| train0 内存/yield 请求排队等待（daemon 原字段） | 16818.827339 ms | 41336.661967 ms |
| 原 source 结果 | PASS | PASS |

精确原文、事件 JSON、trace SHA256、源码 SHA256 与摘录已保存为 `analysis/mixed-priority-wait-receipt.json`；此 receipt 只读两份约 1 MiB trace 的固定范围，没有修改 run。旧 24 请求目录若未存 `active-request-state-window.json`，receipt 明记缺失，不补写旧 run 的结果。

两轮 `daemon.trace.log` 的关键链路都位于相同行号：

| 原文位置 | 24 请求轮 | 48 请求轮 |
|---|---:|---:|
| 行 206，train0 message_id=5，20 MiB 内存/yield 请求 | PID 1229423 | PID 1252742 |
| 行 207，pause/yield；active 仅余 LLM，mono ns | 294838701384128 | 295359179986683 |
| 行 208，LLM confirmed_exit，mono ns | 294855519457009 | 295400515865702 |
| 行 209，train0 被选中，mono ns | 294855519727768 | 295400516256414 |

行 209 均记录 `yield_exempt=true`、`priority=1`、`off_gpu_bytes=0`、`overdue=true`。48 请求轮在行 207 与行 208 之间没有其他 trace 行；选择发生在 LLM confirmed_exit 后约 0.391 ms。先前行 203–204 显示 LLM 与 train0 曾同时在 active 集合，因此这不是运行时完全禁止二进程注册/激活，而是该内存请求离开 active 后的恢复路径受限。

两轮行 213 的恢复时 budget 为 resident=455081984 bytes、request=20971520 bytes、headroom=3839885312 bytes，行 218 为 `No migration needed`。这些是在 LLM confirmed_exit **之后**观测的值，只能说明恢复时无需搬运，不能推论整个 16.8/41.3 秒等待期间都存在相同物理显存余量。48 请求轮 stage4 已在 295359097954290 ns 被 controller 允许，早于行 207；该阶段的长等待发生在实际进入 scheduler 的内存/yield 路径，而非 controller 尚未批准首步。

完整 model+gradient+Adam 状态以 `storage_manifest.phase=after_first_optimizer_step` 为准：24 请求轮 train0/train1 为 294856165378061 / 294860442955074 ns；48 请求轮为 295401232197372 / 295405640918582 ns，分别位于两任务日志第 533 / 515 行。`first_step_ready` 比该 manifest 稍晚，二者不混用。48 请求轮 LLM 最后一条请求在这些完整状态出现前结束，所以该 run 的 `active-request-state-window.json` 保持 INCONCLUSIVE、交集请求 ID 为空。这里的交集定义是 CPU 观测的请求服务与逻辑状态 lifetime，仍不等同于同时 GPU 执行。

## 对应源码

路径均相对 `/home/biubiu/Nixie`，精确行内容及文件 hash 在 receipt 中冻结。

1. `src/daemon/src/runtime/schedule/policy.rs:198–218`：`apply_research_order` 在存在 `is_yield` 请求时直接返回；注释明确保留 allocation/yield 的既有锁安全顺序（第 200–201 行）。因此研究策略的普通请求重排并未覆盖此请求。
2. `policy.rs:254–266`：`YieldThenRequestSchedulingAndMem` 形成 yield 的 idle 请求和 `is_yield=true` 的 scheduling 请求。`policy.rs:334–337` 的空闲 co-fit 槽位绕过仅接受 `!request.is_yield`。`scheduler.rs:346–353` 也仅从 `hybrid_pending_normal_pids` 筛选 co-fit 候选。
3. `policy.rs:618–620`：研究策略的 overdue 优先恢复只对 `!queue_front.is_yield` 生效。`policy.rs:625–632` 的其余路径要求候选优先级不低于当前 active 进程，否则 `DenyPreempt`。训练为 batch、LLM 为 interactive，恰好进入此拒绝条件。日志 `max_wait_ms=1500` 不能被解释为所有内存请求等待均不超过 1500 ms。
4. `scheduler.rs:374–384` 将该内存请求送入 `handle_sched_request(..., Some(memory_request))`。`scheduler.rs:1060–1087` 的保持 resident 快速路径要求没有内存请求；带内存请求进入停止/迁移规划/再启用路径，即便最终规划为无需迁移。
5. 原 `scripts/run_mixed_capacity.py:64–72,203,217–230` 在 CUDA 客户端注册后设置训练 batch，并在 stage4 前确认 LLM 和训练优先级。第 231–242 行规定 Nixie 的 train1 要等待 train0 的 `.first-step-ready.json` 才启动；第 243–245 行在两份完整首步状态准备好之后才释放 hold。
6. `scripts/capacity_worker.py:182–214`：构造 Adam 时状态是 lazy；初始 ready 只有模型，backward/optimizer.step 后第 212 行才输出上述完整状态 manifest。因此不能将初始 ready 当作两份训练状态已经建立。

20 MiB 请求发生在首步执行阶段，但现有 trace 未给分配的 Python/CUDA 调用栈，不能把它进一步指定为 Adam 状态、activation 或 cuBLAS workspace 中的某一个。

## 独立的同优先级归因对照

新 `scripts/run_mixed_equal_priority.py` 从冻结原 runner 按字节复制，只修改三处：说明用途的 docstring、`metadata.priority_intent` 两项训练值、真实训练 `set_priority` 参数；二者都如实变为 interactive。旧函数名 `should_set_batch_priority` 仍保留以避免额外差异，stage 门控行为未变。原 runner SHA256 为 `22a0bc76c9ee9ad26028c007793ada5ae76237a4f401465b85ba28953bd8c847`；新 runner 为 `85a9381447ad25a9a05a2025a4a663487a4243991035e6e52037d77e86c5fbb0`。

精确 diff 为 `review/mixed-equal-priority-runner.patch`；4 项纯 CPU 检查通过，验证原始 hash、全部字节差异仅限三处、metadata 与实际 priority 命令一致、原 stage/config/arrival 函数 AST 不变。原 CPU 输出与 freeze 位于 `review/mixed-equal-priority-cpu-tests.log`、`review/mixed-equal-priority-freeze.json`。canonical 的 `scripts` 普通文件被完整保留，新脚本副本放在 `mixed-priority-diagnostic-source/`，实际运行源为原 Windows artifact scripts 目录。

预声明对照只做固定 48 请求、burst4000 ms、32 steps、seeds20/21、q250 的 Hybrid 一例和 Temporal 一例；保持安全阈值、监控和 deadlines，不修改 runtime，不追补已停止的正式矩阵，不重试寻求 PASS。它只检验优先级归因以及实际请求服务与三份完整逻辑状态是否相交；无论结果如何，均单列为归因诊断，不纳入正式性能统计，也不自行构成显存容量收益或 GPU 执行重叠证据。

## 后续完成结果：同优先级归因对照

上述预声明两例现已完成；这里只追加结果，不改写前两轮异优先级实验、原脚本或原 verdict。两例原始目录仍位于同一个 `mixed-capacity-runs/`，实际 runner 为已冻结的 `run_mixed_equal_priority.py`，没有新增实验或重试。

| 诊断运行 | 数值/应用结果 | 独立 backend 顺序 | 请求服务与完整状态交集 |
|---|---|---|---|
| `20261024-054643-288046-hybrid-w10240-s20-n2` | source PASS；独立 mixed 校验 PASS；LLM/train0/train1 退出码均为 0 | PASS_ORDERED_EVIDENCE | PASS；两份完整训练状态共同存在 10.617872886 s，其间与 9 个前台请求服务区间相交 |
| `20261024-054759-914332-temporal-w10240-s20-n2` | source FAIL；监控因主机 RAM 低于既定阈值安全中止，三应用未完成 | PASS_ORDERED_EVIDENCE | 不作为完成性、交集成功或性能收益证据 |

Hybrid 的 `active-request-state-window.json` 给出完整训练状态共同区间 `[295940813620086, 295951431492972]` ns；与之相交的前台请求 ID 为 12–20，共 9 个。来源同时包括该 run 的 `results.json`、`independent-mixed-validation.json` 和 `backend-order-gate.json`。这是 CPU 观测的前台实际服务区间与逻辑状态 lifetime 的交集；并不意味着三个作业同时执行 GPU kernel，也不证明这些状态同时全部物理驻留 GPU。

Temporal 的 `launcher-error.log` 保留 `resource_safety_floor` 原始观测：`mem_available_bytes=1563041792`，低于 1536 MiB，即 1610612736 bytes；同一有效观测的 `gpu_free_bytes=2050936832`，高于 1 GiB GPU 阈值。因此这次停止归因于主机 RAM 安全门，不能将 backend 顺序通过解释为应用完成，也不能用未完成运行给两种机制做性能排名。

在此次固定配置下，将训练提升到与 LLM 相同优先级后，Hybrid 单例获得此前两轮未观测到的完整状态/前台服务交集。这与前述内存/yield 请求受到优先级门控的源码与 trace 链路一致，支持该具体配置的阻塞归因。它不能证明所有工作负载的优先级问题已普遍消除、不能外推长期公平性，更不构成性能收益结论。两例仅保留为归因诊断，不纳入正式性能矩阵；后续不追加 GPU 实验。
