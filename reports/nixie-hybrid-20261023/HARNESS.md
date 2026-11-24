# Research C 独立实验工具

本目录新增工具使用现有 WSL2、PyTorch 和 Nixie 二进制，不安装依赖。导入工具不会启动 daemon 或 CUDA 任务。源代码改动与 build 由主任务管理。

`scripts/run_hybrid.py` 支持以下独立阶段：

- `regression`：所有实验调度开关关闭，双进程 1024×1024 矩阵正确性回归。
- `spatial-smoke`：共享 managed-residency 预算 512 MiB，2 个各 96 MiB 的 allocation/ATen elementwise 任务，active group 上限 2。
- `hybrid-smoke`：预算 288 MiB，3 个各 96 MiB 的 allocation/ATen elementwise 任务，active group 上限 2；要求观察到真实 GPU→SHM 与 SHM→GPU 复制。
- `pilot`：先通过低压力 spatial gate，再执行 3 次 hybrid pilot。
- `matrix`：固定随机顺序的 5 次 Native、同协议 temporal FIFO（active 上限 1）、hybrid FIFO（active 上限 2）对照。时间片、输入、预算、固定工作量一致；Native 不接受 Nixie 调度。
- `profile`：单独的设备时间线 cohort，2 个固定 128 MiB 的 ATen elementwise 任务。每轮 16 次完整 add_ 遍历，不增加 buffer 尺寸；分别运行 Native、temporal、spatial，使用现有 `torch.profiler` 导出 Chrome trace。
- `restore`：恢复普通 daemon 配置，关闭此阶段实验开关。

默认存储目录为 `/home/biubiu/nixie-experiments/hybrid-20261023`，每次运行同时镜像回当前目录。每轮保留任务日志、退出码、daemon 两种日志、采样、Git diff、二进制及 workload SHA256。每个 buffer 的完整 min/max/float64 checksum 都执行，日志中前 8 个 buffer 的 extrema 只是预览，checksum 覆盖完整 WSS。

`validate_hybrid.py RUN_DIR --require-two-active --require-migration` 独立核验原子 active-set、整个组暂停确认、真实复制、coherent admission（含 pending allocation）、完整 integrity、固定工作量、退出码和残留进程。Stop token 中每个仍存活目标必须有同 PID/sequence 的 sidecar `quiesce_begin`/`quiesce_end`，时间落在本次 Stop RPC 区间，且 end 的 in-flight 为 0、CUDA sync 成功；dead 例外必须由 daemon 明确记录 OS 确认死亡且发生在该任务完整完成后。迁移的每个 PID 必须属于本次已核验 stop 集合。Enable 必须匹配前一代 coherent admission，成员变化必须守恒。原子事件不以跨进程 status 快照相加代替。事件缺失、校验失败、迁移失败均保留失败目录并停止后续实验。

`device_overlap.py RUN_DIR` 仅统计 Chrome trace 中实际 `kernel` CUDA 活动。要求每份导出包含 `baseTimeNanoseconds`，并与任务 Unix wall-clock anchor 相容。此条件仅建立名义时间对齐，不给出跨进程 CUPTI/host 校准误差上界。因此当前工具即使导出成功，也仅保存候选相交区间，跨进程设备并发结论一律保持 `UNMEASURED`，直到另有独立误差界限证据。CUPTI 不可用、无 GPU kernel 或时间基不明也写 `UNMEASURED`；CPU Enable 或 active group 重叠不算设备 kernel 重叠。profile 任务的耗时不可直接与未插桩性能 cohort 比较。

已完成只读 API 探测：现有 PyTorch 为 2.9.1+cu128，`torch.profiler` 声明支持 CPU/CUDA activity。此检查没有运行 GPU 工作量，不能保证本机 CUPTI 导出最终可用。已有 NumPy 缺失警告，此阶段不需要 NumPy。

`test_evidence_checks.py` 包含 18 项纯标准库、无 GPU 的合成核验测试，覆盖缺失/失败/非零 in-flight/过时 sidecar ack、Stop token 漏目标、迁移越界 PID、Enable 代际和成员守恒、退出例外、未结束 Stop、pending bytes 预算、完整 inventory、跨 PID 相交与接触区间、同 PID 多流去重及名义时钟不能证明设备并发。这些合成输入只用于工具自检，不写入实测表。

Hybrid cohort 暂时只覆盖已审核的 allocation 与 ATen elementwise 调用路径；`torch.mm`/cuBLAS、CUDA graph/capture、async allocator、第三方及直接 driver launch API 均排除。前阶段矩阵正确性不能替代这些 API 在 Hybrid 下的覆盖证明。flags-off 回归仍保留原小矩阵测试。

此文件描述实验接口与核验条件，不是运行结果；实际通过、失败与设备重叠结论必须以每轮保存的证据为准。
