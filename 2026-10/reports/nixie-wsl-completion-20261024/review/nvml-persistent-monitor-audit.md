# 持久 NVML 控制查询 V2：安全边界与证据

当前冻结 helper 的 **17 项 CPU 测试通过**，12 对空闲同设备 NVML/CLI 对照通过，启动及关闭成功。随后唯一一次 W12288 高点预检 **050624 因 combined_query_stale 安全中止，原结果 FAIL**：内存 API 已成功，但父进程接收后至最终年龄检查的路径迟滞，超过原 3 秒限制，因此未使用该值继续实验。按预定规则，该高压范围为 **BLOCKED_MONITOR**；不延长 deadline、不用旧数值补判、不再次循环重试。V2 保持冻结，较低压力 W8192/W10240 另行验证。GPU 空闲 1 GiB、系统 MemAvailable 1536 MiB 门限不变。

## 机制及其限制

`scripts/nvml_persistent_probe.py` 在实验启动前创建只读的独立进程。NVML 库加载、初始化、GPU 0 句柄和 UUID 查询只在这个进程启动时完成一次，启动 handshake 也有 3 秒限制。每次资源检查仍提交新请求，调用一次新的 `nvmlDeviceGetMemoryInfo`；**预初始化不是预取或复用显存数值**。没有 CUDA 上下文创建、显存分配或计算。

每个请求有 session、递增序号和随机 nonce。响应须匹配请求、子进程 PID、启动时 GPU UUID、固定设备索引与库路径，且当前 API 成功、数据账目完整。接收方拒绝旧响应、错序、错误身份、额外响应帧、格式错误、提前退出和不完整输出。每次 RAM 读取开始至响应解析完成共用原 3 秒预算；阶段、父子进程时间须单调有序，迟到成功不能准入。

请求失败会使本会话不可复用，并结束自有只读子进程。不会自动重启、重试原请求或回退 sampler/缓存。环境固定为 context 启动时的值；后续 loader 相关 `LD_LIBRARY_PATH / LD_PRELOAD / LD_AUDIT / LD_BIND_NOW` 改变会拒绝请求，无关的 NIXIE 研究参数改变允许。子进程去掉 `LD_PRELOAD`，使控制查询不经过实验拦截层。

会话退出时在有界时间内调用 NVML Shutdown 并验证子进程正常退出。Shutdown 失败、ACK 后不退出、非零退出或超时都有失败 receipt；不会因为已经看到应用成功就把这些关闭错误当作通过。外层 cohort 包装/driver 必须在 context 关闭完成后才能写最终 PASS；单次运行先产生的结果与最终 cohort 资格要分别保留。

本机制仍是普通用户进程，无法保证任意操作系统失调下精确在第 3 秒执行杀进程。3 秒约束是成功结果的接纳上限；超时检测、日志保存与清理可能晚于这一时刻，但不会授权迟到数值。它不是新增独立硬实时看门狗。

## 阶段证据

子进程在库加载、每个 NVML 调用、每个请求的开始/结束向独立 stderr 日志写一行 JSON 并 flush，包含 session、seq、nonce、pid、单调时钟和 API 返回码。标准输出仅承担逐行响应。父进程失败时保留已读 partial stdout、stderr 最后 64 KiB、请求身份、父进程时钟、子进程退出状态；完整阶段文件另行保留，不只依赖尾部截断。

若最后事件是 `nvmlDeviceGetMemoryInfo begin`，只能说已观察到进入这个调用包围区间；不能排除该进程随后被调度挂起、日志 I/O 阻塞或其它系统因素。没有 end 不能直接等同“驱动 API 内部死锁”。同理，完全没有本次 begin 时必须报告尚未观测到对应阶段，不能补造执行进度。

阶段 flush 本身也是插桩开销；memory-query 包围区间含调用周边观测，不应宣称纯 NVML 内核执行时长。完整分布按请求计算，失败请求单列而不从分母删除。

## 验证与冻结

- helper SHA256：`287e31b951051beeb75158e8d64c821449b54cecf38da8abf78fb8accec977bc`。
- `test_nvml_persistent_probe.py`：17 项 CPU 测试通过，6.075 秒。使用假库或纯 CPU 子进程，不调用 GPU。
- 反例覆盖：每个 NVML 阶段失败；启动、请求、Shutdown 超时；Shutdown ACK 后挂起/非零退出；partial stdout 与阶段保留；旧成功 replay；错序、nonce、PID、UUID、调用链、时间与账目；无 context 禁止查询；并发调用/loader 环境变化拒绝并使会话失效；恰好原两条安全线成功，低一字节失败；RAM 花费计入同一个 deadline。
- 空闲对照：`monitor-controls/20261024-044345-129109-persistent-idle-comparison`，12 对 PASS，启动/关闭成功，预设同设备顺序比较容差 16 MiB；direct 最大 0.967552 ms，CLI 最大 77.201246 ms。仅证明空闲正对照，不外推高负载或确定性能收益。
- 原 V1 helper、原 launcher/sampler、旧结果均保留。新 cohort 身份独立于旧 CLI 与 V1；不得混合三种口径的时间。此处没有修改 Rust。

NVML v1 内存结构体与接口依据 [NVIDIA 结构体文档](https://docs.nvidia.com/deploy/nvml-api/latest/api/structnvmlMemory__t.html) 和 [设备查询文档](https://docs.nvidia.com/deploy/nvml-api/latest/api/group__nvmlDeviceQueries.html)。WSL 返回不支持或不一致值时按未知拒绝，未以平台限制为理由放宽安全条件。

## 归档边界

canonical 根目录的 `scripts` 当前是一个已有普通文件，内容为其它 CPU 测试；本次未删除、移动或覆盖。helper 的执行原件仍在 Windows artifacts 的 `scripts/` 下，canonical 副本放在独立 `monitor-source-v1/`、`monitor-source-v2/` 目录。CPU 日志、冻结清单和审计报告放在既有 `review/`；原失败 run 目录保持只读。

## 唯一高点预检 050624 的精确失败窗口

原始 run：`capacity-runs/20261024-050624-980341-direct-monitor-gate-w12288-s41-n2`；monitor：`direct-monitor-cohorts/20261024-050624-230738-pilot`。两任务被控制器取消，退出码均 -15。只读统计、原始文件哈希与失败阶段完整行保存在 `analysis/monitor-direct-v2-050624.json`。不把被取消的运行解释为完整应用正确性 PASS。

本 monitor 会话共 385 次资源观察：384 次通过资源检查，1 次失败；384 个接纳请求中超过 3 秒的查询数为零。成功请求的父进程查询包围区间中位 0.8262835 ms、p95 19.25574205 ms、p99 1425.20601662 ms、最大 2312.842273 ms。RAM 读取开始到包装层成功记录的最大年龄为 2879.956060 ms。最小接纳 GPU 空闲 2,141,798,400 字节，最小 MemAvailable 2,675,994,624 字节，均高于原门限。这些是成功样本分布，失败单列，不能从分布删掉失败后宣称全部成功。

失败请求的 session `43ade2a819529384d89bbf0bdc3c4bef`，seq 385，nonce `281e92aac1b2ec441c073495800ec0ac`，probe PID 1044629：

| 事件 | 单调时钟 ns | 含义 |
| --- | ---: | --- |
| RAM/父请求开始 | 293642316752438 | 原 3 秒年龄预算起点 |
| MemoryInfo stage begin | 293642317181538 | 已观察到调用包围区间开始 |
| MemoryInfo stage end | 293642317393788 | NVML 返回码 0；区间 0.212250 ms |
| child request end | 293642317449171 | 本次 child 请求状态 OK |
| parent 完整响应接收时间 | 293642317577630 | 父请求包围区间 0.825192 ms |
| wrapper 错误记录时间 | 293646574016170 | combined_query_stale 已抛出并经过异常清理 |

父进程接收至 wrapper 错误记录相差 4.256438540 秒。源码上的区间包含响应 JSON/身份校验、同步 receipt 写入、对象构造、最终 freshness 检查，以及错误后的结束子进程和异常传播。没有单独的 receipt-write 完成时钟，也没有精确保存 freshness 判定时钟，所以**只能定位到接收后的控制路径，不能认定全部 4.256 秒都花在写文件、CPU 调度或某个系统调用里**。原条件是在错误清理前发现从 RAM 起点已经超过 3 秒；后来记录的 wrapper 时间不能当作该条件的精确触发时刻。

该会话全部 385 个 MemoryInfo stage 都有成对 begin/end，最大区间 14.989560 ms；子进程 request stage 最大 2312.269510 ms，其跨度包含周边诊断写入和调度。不存在未匹配的阶段事件。失败 seq385 明确不是“尚未返回 MemoryInfo”的证据，V1 的 UNKNOWN_STAGE 也不能据此追认成同一原因。

## 仅供后续的日志隔离建议，未实施

若未来单独研究监控，应把控制接收路径的同步磁盘写入移至独立、内存有界的 logger：每条消息携带请求身份、生成时间及最终准入/拒绝；控制进程以不阻塞的有界通道提交，通道满或证据通道失效即中止，不能悄悄丢日志继续。logger 的文件写出与最终 flush/drain 必须在最终 cohort PASS 之前验证，写入失败使证据不完整，不能纳入成功 cohort。

需要新增至少三个互不混淆的时间：响应校验完、证据消息已提交、紧邻控制决策的最终 freshness 检查；CPU 反例覆盖 logger 挂起、队列满、写盘失败、断管、未排空关闭及父进程被调度延迟。新的 logger 不能取代最后年龄检查，也不能让早期 API 成功自动获得工作授权。即使隔离磁盘写入，普通进程调度仍没有硬实时保证，不能保证解决当前高压问题。

这是一份后续设计建议，**本次未改 V2、未启动新高压重试**。任何实现都构成新的观测/控制口径，需要新对照与新 cohort，不能更改本次 FAIL 或绕过既定 BLOCKED_MONITOR 边界。
