# Pythia 前台 + 两个真实训练后台：最小编排接口

仅设计，未改 runner/worker，未运行 GPU。目的：补上 G3 的前台延迟与后台有效进展，同时避免把两训练准入结果泛化为交互混合负载容量收益。只有较大状态双任务门通过后才进入本项；否则先用 W8192 的安全共存控制组并明确它不证明物理超额。

## 可直接复用的进程与文件

- `real_app_worker.py --kind llm --run-dir RUN --assets APPS --seed S --backend native|nixie`：已有 Pythia-14M、完整逐 token logits hash 与 tokenIDs、TTFT/TPOT/e2e、`llm.ready.json`、`arrivals.jsonl` 接口。
- `capacity_worker.py --job train0|train1 --width W --steps N --seed S|S+1 --batch 128 --staged`：保持相同数据、steps、hash/eval；用已有阶段许可做安全准入。Nixie 可 `--hold-after-first-step`，但所有首次初始化/hold 都计入后台到达至完成。
- 同一 `go.json` 可带 `monotonic_ns` 与 `requests`；两个 worker 对额外字段无冲突。foreground 名 `llm`，后台名 `train0/train1`，文件名无冲突。
- 新 mixed runner/manifest 单独 cohort，避免改变已冻结双训练 runner 的口径。容量 validator 继续验证两个训练结果，已有真实应用 validator 验证 llm，外层合并结果。

## 输入 manifest 建议

记录 `scenario_id, backend, policy, seed, width, steps, batch, requests, tokens_per_request, prompt_ids, offsets_ns, arrival_trace_sha256, worker_sha256s, immutable_asset_hashes, build_hashes, managed_budget, quantum, active_limit, shmem_base, hostmem_base, hostmem_burst, safety_floors`。

训练与每条前台请求都要有 **external_arrival_ns / admission_ns / completion_ns**；拒绝与超时保留在分母。前台到达由绝对偏移列表预先冻结，以独立时钟循环发出，不能等待上个请求或某个后台完成后才发下一个。记录 scheduled 与实际发送时刻及抖动。

先统一预热 Pythia，记录其物理独占增量及初始化时间；前台预热同样用于所有策略。共同 epoch 时两个训练请求到达，开始计后台排队与冷启动。前台请求按照冻结的 epoch-relative 时间表到达；不要为等待 Nixie 的全部状态 ready 而把到达时间往后移。后台阶段等待若阻塞推理必须体现在 TTFT/e2e 中。若另做“所有状态预装的纯切换”控制组，应独立标签，不能与包含冷启动的端到端样本合并。

## 三个运行层级

1. **控制 pilot**：W8192，两个32步后台，短前台序列，确认三个进程的输出、监控、记录接口；若 GPU cap+三个非管理开销不满足 1GiB 余量，拒绝，不降低门限。
2. **瞬态压力**：选择已通过两后台门的最大 W，保持32步；预设前台到达跨越两个后台初始化、同时活跃及一个后台结束窗口。使用独占实测时长制定固定 offsets，然后在所有策略复用。完成后据实际状态存活/迁移交集标记“观测到瞬态压力”，不能只靠场景名称。
3. **持续压力**：同 W，后台延长为128步（必要时依据已测耗时选64），前台固定请求覆盖其有效训练区间；必须在现有 LLM worker 90秒窗口和300秒总时限内。首次只做一个 bounded pilot，成功后才扩展独立种子。实际重叠持续时间/后台step进展是判定依据。

## Native 排队公平性

Native 使用与 Nixie 相同的优先级意图：Pythia 交互，训练批处理；前台驻留增量先从准入预算扣除。训练按 FIFO 及实测独占需求准入；若一份训练+前台可安全运行，须允许它运行，不能为了弱化基线把三进程强制全串行。第二后台若不满足容量而排队，继续服务前台。两后台相同到达与种子、相同总训练步数、相同前台请求列表。

同时保存 Native-concurrent 的预审：不满足安全预算则 `NOT_RUN_SAFETY`，禁止强迫 OOM；这不是实际 OOM 或应用失败。Native admission 的排队时间仍进入后台总耗时。Nixie 的预装、暂停及初始化等待同样进入总耗时；另报训练内时间帮助定位。

## 独立验证与停止条件

- 每个 seed/shape/steps 的训练与 native solo 全loss、model/Adam hash、accuracy 精确匹配；前台与同 seed/prompt/token setting 的 native solo 完整 token/logits hash 匹配。
- 同时运行数由 ready/first-step/complete 生命周期和 status 验证；真实 GPU 执行重叠仍必须引用 CUPTI 设备区间，不能用 status 3 procs 或进程存活交集代替。
- 前台报告请求完成/拒绝/超时、P50/P95 TTFT、TPOT、e2e；小样本不包装稳定P99。若采用相对 SLO（例如同 cohort solo P95 的2×/4×），在试验前冻结，并明确为研究敏感性分析，非外部服务承诺。
- 后台报告有效steps/s、各job排队/到达至完成、makespan、最小进展和最长无进展区间。无进展则停止，不能只报前台更快。
- 容量分列：真实存活 parameter/gradient/Adam 字节、采样物理NVML使用、逻辑cap、sum-solo峰值压力代理。三个客户端的未管理开销及 SHM/HostMem **含burst** 需入预审；全局RAM1536MiB、GPU1GiB门限继续有效。
- Host/Disk 迁移仅在修复后 CPU 往返、完整运行输出、raw-storage 与停机取消验证均通过后视为受支持。当前 W12288 RAM 两轮失败不能靠小模型前台补成容量收益结果。

## 当前 runner 冻结前复核

`run_capacity.py` 已将应用完成时刻设为最后 worker.complete 的 monotonic_ns，controller_finished_ns 单独报告；不同策略不会因采样器/日志收尾延迟而被错误计入应用makespan。Nixie cap+384MiB/client 预审、拒绝分母、worker/runner/data-manifest哈希已加入。仍需注意预审不包含 SHM+host burst 的全路径峰值保证，外部采样不是连续物理证明；原 sampler 对 native ready 名匹配不足，Native RSS 不应作为已完整覆盖的主机归因证据。
