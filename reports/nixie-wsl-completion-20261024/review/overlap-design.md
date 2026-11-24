# WSL G1 设备执行证据：执行前设计及边界

日期：2026-10-24。目录内脚本仅属于本轮证据；旧封存目录与项目 `sources/` 没有修改。此文件先于 GPU cohort 编写，GPU 结果应读各 run 的 `metadata.json`、`device-overlap.json` 与原始样本。

## 已有证据与现场工具

旧 `device_overlap.py` 只接受 Chrome 的真实 CUDA kernel activity，并拒绝把主机 Enable、launch 或 memcpy 当作 kernel。此前 WSL CUPTI 12.8.90 的 Native `cuptiSubscribe` 与 concurrent-kernel enable 均返回 `CUPTI_ERROR_INVALID_DEVICE`；torch trace 没有 CUDA kernel。该结果不能归因于 Nixie，也没有证明是权限问题。

服务器 checkpoint1 是用户粘贴的 RTX 5090 Native+MPS Nsight 区间表；两个 kernel 名各六条，候选区间并集重叠约 82.448 ms。它不能替代本机 WSL 校准、提供原始 profiler 文件，或证明 Nixie+MPS 兼容。

本轮只读检查 PATH、`/usr/local`、`/opt`、`/usr/lib/wsl`、Windows `Program Files/NVIDIA Corporation`、`Program Files (x86)/NVIDIA Corporation`、常见 Nsight 独立目录及 CUDA Toolkit 目录。未找到 Nsight Systems CLI、nvcc、MPS control/server；已有 Python 环境带 NVRTC12、CUPTI12。完整目录、文件哈希与命令结果在 `../inventory/overlap-tools/`。初版 `/usr/lib/wsl/**/*mps*` 搜索命中了两个名称包含子串的无关 Windows driver 文件；它们不是 MPS 工具。脚本已改为完整可执行文件名。

`UNAVAILABLE_TO_TEST_EXISTING_TOOLS_NOT_FOUND` 只描述本机已有工具状态，不能推断“WSL 架构绝不支持 MPS”。本轮不安装驱动或系统依赖，不启动不存在的工具，也没有关闭共享 MPS server。官方 MPS 文档列 Linux/QNX 支持范围，并不单凭该表确认此 WSL 组合。[NVIDIA MPS considerations](https://docs.nvidia.com/deploy/mps/latest/when-to-use-mps.html)

官方 WSL 文档列出符合 OS、GPU 和驱动要求时 Nsight Systems CLI/CUPTI trace 的支持条件，因此不把当前错误泛化成所有 WSL 的限制。现场必须以实际 API 返回和 trace 内容为准。[CUDA on WSL](https://docs.nvidia.com/cuda/wsl-user-guide/index.html)

## 执行矩阵与资源界限

由主协调者串行运行，避免与退出阶段修复或容量实验争用 GPU。脚本本身不修改 daemon。

| 次序 | 入口 | 目的 | 预定义判定 |
|---|---|---|---|
| 1 | `overlap_diagnostics.py --probe` | 独立 Native CUPTI 订阅/enable + 256×256 torch profiler | 记录精确返回码；只有非零真实 kernel activity 才算 profiler 正控成功 |
| 2 | `run_overlap.py --backend native --mode single-stream-pair` | 同一 stream 两 kernel 的顺序负对照 | 全部输出正确且包络无交叉；有交叉则测量无效 |
| 3 | `run_overlap.py --backend native --mode dual-stream` | 同一 context 的两个 nonblocking streams 正对照 | 报告设备包络及采样交错；不预设一定能观察重叠 |
| 4 | `run_overlap.py --backend native --mode two-process` | 两个真实 PID 的普通 CUDA context 对照 | 校验同一 GPU UUID、固定探针与所有退出码 |
| 5 | `run_overlap.py --backend nixie --mode two-process` | 同一探针经 Nixie；主协调者分别配置许可=1/2、全部驻留 | 所有关键 API 的 dladdr 必须指向 sidecar；另外关联 daemon 许可/ACK 原始记录 |

每个任务仅申请两个各 262,176 B 的原始 CUDA 输出数组（共 524,352 B）。默认每轮一个或两个 10 ms、小 grid 的 kernel，共八轮；允许范围限制为 1–32 轮、每 kernel 1–20 ms。每个 kernel 只用 1 CTA / 32 threads，其中 lane 0 执行诊断，不代表真实应用性能。

NVRTC 在 CPU 上将冻结源码编译成 **sm_120 原生 cubin**，没有先生成 PTX 再跨目标 JIT。已完成 CPU-only 编译，不调用 CUDA 初始化；源码/cubin/NVRTC 哈希保存在 `../inventory/overlap-compile-cpu/`。NVRTC 官方说明它可以在无 GPU 的机器运行，并提供 native CUBIN 接口。[NVRTC](https://docs.nvidia.com/cuda/nvrtc/)

公共 `cudaLibraryLoadData` / `cudaLibraryGetKernel` 返回的 `cudaKernel_t` 作为 `cudaLaunchKernel` 参数；本机 CUDA12.8 头文件包含该形式支持说明。调用经 `CDLL(None)` 解析并验证 `cudaLaunchKernel`、malloc、free、memcpy、同步都绑定 sidecar，避免用未拦截 `cuLaunchKernel` 绕过 Nixie 许可。[CUDA Runtime execution control](https://docs.nvidia.com/cuda/cuda-runtime-api/cuda_runtime_api/group__CUDART__EXECUTION.html)

## 设备时钟能证明什么

kernel 自身反复写出 `%globaltimer`、`%smid`、依赖算术 checksum 及算术迭代计数，并记录 begin/end、任务 tag、轮数；每次输出复制到主机后验证结构、顺序、边界、样本数量和退出码。主机以模 2^64 的仿射递推独立复算每个 checksum，不仅检查时间戳形状。与仅观察主机 launch/Enable 相比，成功样本证明 **这段探针确实在 GPU 上执行并前进**。

但 `%globaltimer` 是 NVIDIA 工具用、目标相关的寄存器，其行为可能变化；`%smid` 可能因抢占重调度改变，不能视为整个 kernel 固定驻留位置。[PTX globaltimer and SMID](https://docs.nvidia.com/cuda/parallel-thread-execution/)

预定义三层结果：

1. `VALID_DEVICE_DIAGNOSTIC`：全部数据完整、同 GPU、同源码、native cubin、校验与退出成功。错误、缺失 worker、不同 UUID、错误时间、缓冲耗尽、单 stream 包络交叉均产生 `INVALID_OR_INCOMPLETE`。
2. `candidate_envelope_overlap_ns` 只计算 begin/end 包络交集；`candidate_short_sample_span_overlap_ns` 只计算间隔 ≤5,000 ns 的相邻样本段交集；`candidate_progress_group_switches` 只统计排序后的组标签切换。**三者都不是已证明的 GPU 同时执行时长。** 区间中仍可能发生未观察的抢占，5 µs 阈值不是经过验证的抢占下界，也不是时钟误差上界。
3. `actual_simultaneous_sm_execution=UNKNOWN`、`gpu_kernel_activity_profiler_status=UNMEASURED`：仅有上述探针时始终保持。没有独立证明跨 SM clock skew 与上下文抢占最小时间，不把样本包络交叉升级为 SM 共驻或真实应用重叠；也不能由一次没有交叉得出“GPU 永不并行”。

若 CUPTI 本轮恢复，会优先扩展同一会话的真实活动采集，保留 PID/context/stream/kernel/correlation 身份，并以 `cuptiGetTimestamp` 的主机前后包围测量建立对齐误差上界；当前独立 torch Chrome trace 的名义 Unix 对齐仍不能自动满足该上界。

此探针不产生 SM 利用率、物理容量收益、真实应用性能或 MPS+Nixie 结论。任何与未插桩运行的时间比较都被禁止。

## 证据与 CPU 验证

每个 cohort 保留原始 task stdout、真实退出码、READY、GO 时刻、完整设备样本、源码与 cubin、编译日志、关键 API 路径、固定二进制哈希、配置、已注册 PID、派生 CSV/JSON。超时只终止该 launcher 创建且记录的进程组。

`test_overlap_analyze.py` 的十三项 CPU 测试覆盖：同 stream 正负对照、双 PID 候选交叉仍为 UNKNOWN、不同 GPU、缺失 worker、非零退出码、倒序时钟、样本耗尽，以及仿射 checksum 与逐步迭代一致、缺失校验、篡改 checksum 拒绝、kernel 日志字段重复 pid 的回归。Python 语法校验通过；最终 CPU 测试日志一起保留。

主协调者需要另行保留该轮 daemon stdout/event trace 和相应配置，完成报告时不得将这里的事前设计写成已经运行的结果。
