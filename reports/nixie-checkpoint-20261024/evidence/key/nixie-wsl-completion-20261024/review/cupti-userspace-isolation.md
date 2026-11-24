# CUPTI 采集链恢复：独立用户态工具，不改驱动或 PyTorch

2026-10-24。此记录的成功标准是实际 CUDA kernel activity 记录及正负对照，不以 profiler 成功退出代替采集成功。

## 结果与适用范围

原环境 CUPTI 12.8.90（API version 26）的 `cuptiSubscribe` 和 concurrent-kernel enable 返回 `CUPTI_ERROR_INVALID_DEVICE`。最初一次诊断在同进程中随后使用 torch profiler，产生额外 `MULTIPLE_SUBSCRIBERS_NOT_SUPPORTED`；原日志完整保留，但不能用这次污染后的结果判断 torch。修正版在新 exec 子进程独立运行 torch 正控，数值正确，仍记录 INVALID_DEVICE、0 CUDA kernels。

本轮下载官方 CUPTI 13.3.75，仅以绝对路径加载其 `libcupti.so`；没有导入 torch、替换 torch 自带 CUPTI、改变 SONAME、安装软件包、改动驱动或系统库。首次 Native 双 stream 实测 `cupti-runs/20261024-0304-native13` 得到：API version 130301，订阅、设备支持、启用、flush、disable、unsubscribe 全部成功；8 条 `device_samples` kernel activity、0 dropped records；原 CUDA12.8 runtime 的数值校验通过。因此 **当前 WSL 的 kernel activity 采集能力已证实，不能继续将 CUPTI12.8 的失败概括为 WSL 全面无法测量**。

该首次正控的 CUPTI kernel 区间交集为 39.256994 ms；自有 globaltimer 区间交集 39.252480 ms，短相邻进度样本区间交集 39.244768 ms。它们来自同一进程的两条 stream。记录 kernel 活动区间不等同于证明两个 warp 同时发射指令或 SM 共驻。完整三模式及 Nixie 对照另由串行主协调者执行，原始记录与分析均保留。

## 官方依据与隔离方式

[CUDA on WSL 正式支持表](https://docs.nvidia.com/cuda/wsl-user-guide/index.html) 列出 Nsight Systems CLI 与 CUPTI tracing 支持条件，也说明不得在 WSL 安装 Linux 显示驱动。[CUPTI13.3 发布说明与要求](https://developer.nvidia.com/cupti-ctk13_3) 支持 CUDA Toolkit 所覆盖架构的 activity/callback APIs，列 Windows driver 610.47；当前驱动 610.74 满足该版本下限。官方 [CUPTI 文档](https://docs.nvidia.com/cupti/13.3.0/main/main.html) 对工具与驱动兼容性给出约束；这不能替代本机 CUDA12.8 runtime 与新工具组合的正控，故本轮实际完成了数值与记录双重检查。

全部包来自 [NVIDIA WSL-Ubuntu HTTPS 仓库](https://developer.download.nvidia.com/compute/cuda/repos/wsl-ubuntu/x86_64/)，校验原索引 Size/SHA256，保留包、索引、提取清单与文件 hash。只提取 CUPTI 动态库、用于 CPU ABI 校验的官方头文件。CUDA13 runtime、Linux libcuda、NVML 或内核驱动均未载入实验进程。

| 包 | 版本 | 字节数 | SHA256 |
|---|---|---:|---|
| cuda-cupti-12-9 | 12.9.79-1 | 12728484 | `a9b48ff6da29ff0f20cd582070ed66f36e9ae971157316bfdf780a9ac9ad6de8` |
| cuda-cupti-13-3 | 13.3.75-1 | 14548860 | `7b6e471eb9b17ef2cf3a60f61b4f711abb0c248c48bc7fd5c6427d7a29b9abe1` |
| cuda-cudart-dev-13-3 | 13.3.29-1 | 1462248 | `600e5cf3685d0afae85970ba02451358068b7b56c954999b9149900ec5d940d9` |
| cuda-cupti-dev-12-9 | 12.9.79-1 | 4082904 | `a5300e7356dbe4e70dfa8faa987febbf96b46946ca4cfb07baa9d5ea18de6bb6` |
| cuda-cupti-dev-13-3 | 13.3.75-1 | 2644480 | `ae700cfed615c9fa8288956b43ec23493bc6cb600ce7289cdf4b566cb6b2ef9f` |
| cuda-crt-13-3 | 13.3.73-1 | 102058 | `145419ba2fc00ce07fc254aa28780aa9c8a7a5be3b57852919d9baf16db00c20` |

独立 CUPTI13.3 library SHA256：`f92e74caf8e788df6b8319ae62de3fecc78ccd7834fadb7c980d5c1618d8269e`。两版本 library 均须与同版本头文件的 CUPTI_API_VERSION 一致。C 编译器对 activity struct 的每个解析字段执行 `offsetof` 与 ctypes 对照；13.3 最新记录为 CUpti_ActivityKernel12，size 232，所读 prefix 112 字节，全部偏移一致。

准备阶段最初将头文件目录压平，导致 CRT 层级缺失；该失败发生在 CPU 编译阶段，不是 CUDA 运行失败。保留初始收据及 layout-build.log，修正后以 `include-tree/` 保留官方目录结构，两版本 CPU ABI 校验都通过。

## 可复核采集、时钟和 UNKNOWN 条件

`cupti_activity_probe.py` 是独立 collector；`run_cupti_overlap.py` 每轮冻结 collector、worker、launcher、analyzer 源码，记录 Nixie 二进制 hash 和真实 API binding。收集所有 activity buffer 原件、每条 kernel 的 PID/context/stream/correlation、逐样本校验值、数值退出状态、丢弃计数、原始 stdout/stderr 和注册时 status。

每进程前后各32次 `cuptiGetTimestamp`，调用两侧用主机 monotonic 时间夹住，保存该查询时刻的 offset 区间；逐 kernel 按唯一 correlation ID 与冻结的 round/lane 发射顺序配对，并验证 lane/stream 一致。正控还验证两个 stream，负控验证同一个 stream。

[CUPTI Activity 时间戳说明](https://docs.nvidia.com/cupti/13.3.0/api/group__CUPTI__ACTIVITY__API.html) 描述 GPU 时间向 CPU 时间的插值；WSL 默认使用 MONOTONIC_RAW。主机 monotonic 与 raw 的频率调整会带来 drift。首次正控前后最窄查询 bracket 宽340/311 ns，但其中心 offset 随时间变化约11.2 us；这不能当作整个 GPU 时间段的 340 ns 校准误差界。globaltimer 与 CUPTI 常量 offset 的逐 kernel 区间没有共同交集，也提示不能不经检查套用单一常量。

因此分析器同时提供真实 CUPTI 活动区间、internal globaltimer 进度、每次时钟 bracket 和条件 offset 一致性，但 `cross_process_gpu_clock_error_bound_ns=null`、`actual_simultaneous_sm_execution=UNKNOWN`。没有独立 GPU 插值误差界时，跨进程带误差保证的 overlap 判定仍为 UNKNOWN；不把 profiler 区间相交自动改称真实 SM 同时执行。不用这类诊断探针耗时推导真实应用吞吐收益。

订阅/启用失败、kernel 缺失、丢包、数值失败、源码不一致、单 stream 出现不合理相交等都不能输出有效证据。0 kernels 必须为 UNMEASURED，不能解释为“没有 GPU overlap”。
