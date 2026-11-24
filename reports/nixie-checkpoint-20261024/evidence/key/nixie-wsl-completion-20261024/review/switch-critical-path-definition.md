# G3 / H2 的 Stop 到有效进度时序分析定义

脚本 `scripts/analyze_switch_critical_path.py` 只读原始 daemon/task 日志和运行元数据，将派生产物写到原运行目录以外的新目录。它不启动 GPU，不改原始结果，也不是正确性验证器。输出状态 `DESCRIPTIVE_ONLY` 表示可描述时序；原运行 FAIL 始终仍是 FAIL。

## 可观测边界

| 区间 | 配对依据 | 可解释的范围 |
|---|---|---|
| Stop 开始 → all_live_stopped | 同一 schedule_switch 包含的 hybrid_stop_start、唯一 stopped 事件 | daemon 停止目标集合的 host 控制包围时间；OS-dead 取消不等于同步成功 |
| lease drain | 同 PID、sequence 的 quiesce_begin → quiesce_leases_drained | 新候选构建有显式零 lease 观测；含少量锁/记录开销 |
| 旧日志 drain + 枚举 | quiesce_begin → device_enumeration 返回 | 合并区间；精确 drain 保持 null，不补造时间 |
| context sync | context_select 返回 → context_synchronize 返回 | cuCtxSynchronize 的 host 包围区间，含调用/记录开销，不是设备活动时间 |
| context setup / finalize | drained → select、sync 返回 → quiesce_end | 上下文准备和退出清理的 host 包围区间 |
| 各层 copy | PID/device/allocation/source，end.duration 精确回指 start | GPU↔SHM、SHM↔HostMem/Storage 的 RPC/CPU 包围区间；终端实际目标可与预定 HostMem 不同（退回 Storage） |
| migration task | start 和 end.duration 回指 | 高层包围区间；源码在检查 Result 前就记录 task_end，不能据此断言成功 |
| Enable | 同一 switch 内且 incoming_pid 匹配的 active_set enable | daemon 收到 Enable 成功后的时间戳，不是第一条 GPU kernel 的开始 |
| 首条有效训练进度 | Enable 后同 PID 的首个有限 loss、递增 step/samples 的 optimizer_step | 训练完成一个更新后的 host 观测；完整数值正确性仍由独立 validator 判定 |

sidecar 没收到 daemon active-set epoch。新 drained 事件的 epoch 明确为 null，保留 PID/TID/sequence/monotonic_ns/active_leases。脚本按 Stop 包含关系关联 daemon 的 stop_epoch 与 ack_epoch，绝不把本地 sequence 冒充全局 epoch。drained 事件只在 lease while 正常结束、CUDA 调用前发出，失败/timeout 分支没有成功 drained。

当前 direct HostMem→Storage / Storage→HostMem 路径没有每块 copy 事件。它们可能存在于 migration_task 包围区间里，但未细分的时间必须留作未归因，不能从差值宣称全部是磁盘 IO。

## 排除初始化、退出与人为等待

主统计只使用 incoming 训练进程的稳态 Stop：完成第一步 optimizer 更新之后；若有 first_step_ready 人为 hold，还须观察 first_step_released。这样首步 Adam 状态分配、模型初始化和实验控制器 hold 不混进稳态调度成本。

完成运行以最后一个 optimizer_step 作为训练结束，之后评估、状态哈希、析构与退出单独保留为排除行。失败运行以明确 failure 或最后观测作为右删失边界；没有首步、hold 未解除、没有 Enable、没有后续有效进度也均保留原行及原因。旧两个 w12288 安全门限失败都在 first-step hold/另一进程未完成首步阶段，因此不能用于稳态 G3 结论。

每个 Stop 记录其对应 Enable 及之后第一条有效训练进度。如果该进度之前又发生其他 Stop，额外计数 intervening_stops_before_progress。该 Stop→进度跨度只能描述观察到的恢复包围时间，不能把它全部归咎于一个切换，也不能把多个 Stop 指向同一个更新的跨度相加。

## 重叠、失败和删失

GPU→SHM 与 SHM→Host/Disk 可以并行或流水。输出以区间并集计算 copy 与控制暴露，并生成原子、不重叠的标签组合分段；每个控制区间的分段总长严格等于 Stop→Enable（或观测删失）的墙钟时长。`GPU→SHM + SHM→Storage` 是重叠标签组合，不是两者耗时之和。

成功 copy 包围并集和缺终端事件的观测并集分别报告。缺 end 的区间以观测截止作为删失端点，不表示 copy 实际一直在执行，更不表示已经成功；失败/cancelled 保留原状态和错误。没有迁移事件的间隙是 unattributed，而不是自动归为调度器开销。完整有效阶段总和也不等于因果 critical path，因为没有设备端完整依赖 DAG。

## 前台请求关联

读取独立 arrivals.jsonl，并将 request_done 按 request_id 精确关联。每个外部 arrival→done 区间输出 e2e、TTFT/TPOT 与 Stop/copy 包围区间的并集暴露。已发布但未完成的请求保留 right_censored、观测下界及 null 完成延迟，不从分母删掉。元数据的声明请求数单独报告，未发布的请求不能凭空获得执行时间。

这是同一单调时钟的时序相关性，不是对前台延迟的因果分摊；后台计算、CPU 干扰、CUDA 内部调度和未观测间隔仍可能影响结果。阶段包围区间可能跨多个任务，copy 暴露表示共享 GPU/后台路径在该请求等待期间存在事件，不证明该 copy 直接阻塞该请求。

## 使用与产物

从现有 scripts 目录运行 Python 脚本，参数为原始 run 路径和 `--output` 指定的新派生目录。输出不得位于原始 run 内；目标已存在则拒绝覆盖。默认只选 daemon.trace.log；不存在时才选 daemon.stdout.log，避免双流重复计数。每个输入记录 SHA-256，关键事件保留原文件名/行号。歧义/重复或畸形输入不会静默去重，而是标为 INVALID_INPUT。

产物包括完整 critical-path.json、简表 cycles.csv、intervals.csv、requests.csv、exclusive-stage-partitions.csv 与 summary.json。本轮有 10 个轻量 CPU 对抗测试：交叠不相加、旧 trace 不补 drain、保留未终止复制、同一步多 Stop 并集、初始化/hold/退出排除、重复/非零 drained 拒绝、真实失败码保留、未完成请求分母、原始行号/畸形 JSON、task_end 不当成功。原始异常运行只用于开发 parser；修复后的正式 cohort 应独立再提取。
# v2 输入补充（2026-10-24）

新 trace 的 migration cycle 纳入 copy 起止匹配，禁止把同一 allocation 的其他 cycle 终态配到当前起点。明确未提交的 OS-dead 取消保留为零宽度观测，不虚构 copy 起点/时间，也不加入成功字节或 copy envelope；ProcessExited 的容量 token 字节独立计数，不能成为复制吞吐。typed Failure、CUDA 精确失败阶段、OS-death 取消与 worker-drained 原始记录进入 terminal_observations。Hybrid fail-closed 事件将该周期标记为 observed_runtime_failure，即使没有 copy end，未完成区间仍保留为右删失。

这些都是描述性统计，不替代独立 backend-order/terminal/protocol/数值门控，也不因取消得到验证而把原始 run FAIL 改成 PASS。v2 CPU suite 共 13 项通过；新增跨 cycle 错配反例、无 RPC 取消不可虚构 copy、缺终态时仍保留 Hybrid failure 反例。旧 v1 派生输出不覆盖；新输出建议使用独立 `critical-path-v2` 目录。

