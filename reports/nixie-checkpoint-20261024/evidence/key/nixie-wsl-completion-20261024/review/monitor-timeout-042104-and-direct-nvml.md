# 第二次资源查询超时与 DIRECT_NVML_V1 安全边界

当前结论：原 `20261024-042104-792291-hybrid-tuned-w12288-s43-n2` 保持 **FAIL / 监控基础设施安全中止**，不重判为应用正确完成。V1 独立 NVML helper 的 16 项 CPU 测试及 12 对空闲正对照通过，但随后 **043343 高点预检仍出现查询超时并保持 FAIL**，因此没有把 V1 视为已经解决负载监控问题。3 秒、GPU 空闲至少 1 GiB、系统 MemAvailable 至少 1536 MiB 的条件未放宽。后续 V2 诊断方案与证据见 `review/nvml-persistent-monitor-audit.md`。

## 原失败证据

原始目录：`/home/biubiu/nixie-experiments/wsl-completion-20261024/capacity-runs/20261024-042104-792291-hybrid-tuned-w12288-s43-n2`。独立只读提取结果：`analysis/monitor-timeout-042104.json`；包含文件哈希、原结果与退出码、时间窗口和原始 GPU 查询文件写入时间。

- 控制器错误是 `nvidia-smi --query-gpu=memory.free` 的 3 秒 `TimeoutExpired`。原失败与任务取消记录保留。
- 独立 sampler 的 135 次 GPU CLI 查询全部成功，零 GPU 查询超时，最长 868.210137 ms。全轮采样最低 GPU 空闲 2,010,120,192 字节（1917 MiB）、最低 MemAvailable 2,700,935,168 字节（约 2575.8 MiB），未采到低于安全线的值。
- 这不证明控制器当时有可用的新鲜样本。第 126 轮 GPU 查询只用 52.170855 ms，但整个采样轮耗时 5.315117079 秒；该 GPU 结果结束时距 stop 文件估算时刻约 5.263663 秒，其原始文件直到 stop 前约 4 ms 才写入。第 127 轮在 stop 附近开始，GPU 结果在 stop 后约 126.663 ms 才返回，文件约晚 2.004 秒才写入。
- 最大相邻采样开始间隔 5.315437559 秒。`status` / `status process` 的阻塞和采样器等待所有子查询的写出方式，与 GPU 查询本身时长需要区分。
- 未保存系统 CPU 利用率、负载或 PSI 的连续历史，不能从本次日志断言 CPU 饱和或证明超时的底层驱动原因。可观察到页、I/O 与等待活动，仅是相关背景。

stop 的单调时钟估值来自最近样本的 wall-minus-monotonic 偏移；文件 mtime 精度与换算都有局限，不是控制器抛异常的精确时刻。上述时间不用于倒推授权或重判原结果。

## 最小控制查询替换

`scripts/nvml_memory_probe.py` 只使用 Python 标准库。控制器通过一个新的 Python 子进程加载固定路径 `/usr/lib/wsl/lib/libnvidia-ml.so.1`，调用初始化、设备数、GPU 0 句柄、UUID、内存信息与关闭库。没有 CUDA 上下文、显存分配、计算、驱动更改或 Nixie RPC。子进程去除 `LD_PRELOAD`，并以隔离解释器模式启动，避免控制查询经过实验拦截层。

成功值必须满足完整调用链全部返回 NVML_SUCCESS，GPU 身份有效，单次随机 nonce 与父进程请求一致，所有单调时钟有序且落在父进程请求范围内，内存账目有效。NVML v1 结构体按 `total/free/used` 三个 unsigned long long 绑定；本 helper 要求 `total = free + used`，不接受缺项、布尔值、负数或 UINT64_MAX 哨兵。ABI 与内存字节语义依据 [NVIDIA NVML 结构体文档](https://docs.nvidia.com/deploy/nvml-api/latest/api/structnvmlMemory__t.html) 和 [NVIDIA 设备查询文档](https://docs.nvidia.com/deploy/nvml-api/latest/api/group__nvmlDeviceQueries.html)。若 WSL 返回不满足此协议的数据，结果为未知并中止，不静默放宽账目。

父进程从启动子进程前计时，剩余等待时间扣除启动开销；超过 3 秒的查询即便随后返回成功也不能准入。RAM 读取到 GPU 查询完成的组合年龄也不得超过 3 秒。异常、非零退出、库缺失、调用失败（包括 Shutdown 失败）、格式错误、过期或错身份数据全部失败，不使用缓存、sampler 回填或旧成功值。GPU/RAM 恰好等于原门限允许，低于一字节或有效 RAM 单位下的下一档拒绝。

这个 3 秒是**单次总查询结果的接纳上限**。普通进程调度及不可中断的系统调用不提供硬实时保证；超时后终止只读子进程的清理可有额外短暂延迟，绝不将迟到值变为成功。没有增加连续独立看门狗或声称在任意系统失调下都能于精确第 3 秒停止 GPU。若新查询在高负载下仍超时，应保留失败并暂停调查，不能盲目延长 deadline。

## CPU 与空闲对照证据

冻结 helper SHA256：`071f427a59c612110278ec4c4f210d3971b965d311f24661647c336b1e6cd68c`。

`test_nvml_memory_probe.py` 的 16 项测试全部通过，实际覆盖多组子反例：每个 NVML 阶段失败、关闭失败、库/符号缺失、错身份/nonce、过期/未来时间、错误内存账目、缺失/重排调用链、无效 RAM、两条安全线精确边界、组合年龄超时、真实 CPU 子进程挂起后超时结束、启动失败与超量输出。测试全部使用假 NVML 库或纯 CPU 子进程，未调用硬件。证据为 `review/nvml-memory-probe-cpu-tests.log` 和 `review/nvml-memory-probe-freeze.json`。

最终冻结版本空闲正对照：`monitor-controls/20261024-043335-151422-idle-comparison`，12 对均 PASS；顺序查询同一设备，以预设 16 MiB 容差比较空闲内存，最大 direct 85.498925 ms、CLI 49.270569 ms。此数据不支持“direct 更快”的结论，也不证明负载下永不超时；它验证替换路径能正确查询同一设备。预冻结版本 043129 的对照独立保留，不冒充最终版本。

## 新 cohort 与历史结果隔离

root 的独立 `monitor_cohort.py` 包装层记录 `DIRECT_NVML_V1` 身份、helper/集成/原 launcher/sampler 哈希、全部成功或失败查询原始 receipt，并恢复包装前函数。原 launcher、sampler、Rust 与旧结果不因本修复改写。原 sampler 继续作为描述性观测，控制准入仅来自本次独立 NVML 请求。

计划的新 Nixie、Native FIFO/concurrent 及 mixed 对照使用同一新监控口径；调度参数 q250 固定，不重新选择最优参数。旧 cohort 的超时 FAIL 继续计入其失败分母，新旧耗时不能混池。新高点预检与正式结果以各自原始结果文件为准。

## V1 高点预检的实际失败

`capacity-runs/20261024-043343-818696-direct-monitor-gate-w12288-s41-n2` 原结果 FAIL，两任务被控制器取消，退出码均 -15。对应 `direct-monitor-cohorts/20261024-043343-324424-pilot` 共记录 307 次资源观察：306 次成功，1 次超时，成功接纳超过 3 秒的次数为零。只读统计与源文件哈希保存在 `analysis/monitor-direct-v1-043343.json`。

成功请求总耗时中位 82.6964395 ms，p95 204.2795525 ms，p99 588.85699735 ms，最长 1687.725146 ms。成功样本中的内存查询包围区间最长 0.303108 ms；父进程开始到子进程 Python 入口最长 1640.219175 ms；子进程包含初始化/关闭的生命周期最长 1424.118275 ms。各项最大值来自不同请求，不能相加，也不能把成功样本的阶段分布替代失败请求的证据。

失败请求父进程开始 `291695241141331`，超时记录 `291698840124389`，观察耗时约 3.598983058 秒；包装层记录结束为 `291698966915407`。V1 未在子进程各阶段实时写日志，超时路径也没有保存 partial stdout，因此本次实际失败阶段为 **UNKNOWN_STAGE**：无法区分 Python 启动/调度、动态库加载、NVML 初始化、内存 API、关闭或退出等待。不能从“成功请求的 memory API 很快”推断失败请求也已完成该 API。超时迟于名义 3 秒反映普通系统调度/等待边界，不构成接纳迟到结果的理由。
