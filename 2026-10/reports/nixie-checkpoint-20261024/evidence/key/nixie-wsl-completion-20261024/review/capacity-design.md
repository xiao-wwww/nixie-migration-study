# WSL 真实应用容量验证：预先冻结的设计与支持边界

2026-10-24。本文是本轮实验前的源码审计和设计，不把脚本、公式或计划标成实测。旧 `nixie-cublas-20261024` 与 `nixie-gap-study-20261023` 均只读。实际运行及取舍由本轮 `runs/`、配置和汇总补充。

目标是分别回答：（1）相同物理资源和安全余量下，Nixie 能否保存并完成需要更大联合驻留需求的真实训练任务；（2）收益是否超过简单串行/容量准入；（3）回收是否损害仍驻留应用。**安全可用容量、managed 逻辑预算和整卡硬 OOM 边界分别报告。** 禁止用固定占位张量代替主结果。

## 已核验的源码约束

| 边界 | 本地代码证据 | 对实验的影响 |
|---|---|---|
| 实验 managed budget 为 64–4096 MiB 的偶数 | `src/common/src/constant.rs::parse_residency_budget` | 不在本轮任意扩大上限；超过 4096 的单进程驻留需求没有通过此协议范围验证 |
| 默认原物理安全余量只有 256 MiB | `residency_eviction_bytes`；`migration_plan.rs::realtime_migrate_task_with_headroom` | 外部监控仍保留至少 1024 MiB，不能把内部检查当成外部安全预算 |
| 2 MiB 最小、128 MiB 最大 VMM handle | `src/common/src/constant.rs` | 大矩阵会拆成多个 handle；完整状态覆盖必须关联 generation 和地址区间 |
| 每个 client 注册整段 SHM | `src/sidecar/src/init.rs::init_mapped_gpu_memory` 的 `cuMemHostRegister_v2` | 3 GiB SHM 是可成为 pinned host 需求的实质资源，不能当成只占地址的稀疏文件 |
| 单 PID 的 SHM 份额受额外预留约束 | `shm_buffer.rs::try_reserve`：已有份额+本次请求+256MiB `>=` 池大小时拒绝 | 3 GiB 池中单 PID 不能占满 2.75 GiB；首块与后续块路径还有差异，不用理论容量替代成功日志 |
| SHM 不足可涉及 HostMem/磁盘 | `migration_plan.rs`、`execution.rs` | 原先只验证 GPU↔SHM 的结论不能自动扩展为所有层级通过；若发生后端迁移需单独核验 |
| Hybrid 当前只允许 1/2 execution slots | `schedule/hybrid.rs::ActiveGroup::new` | 三注册作业不等于三同时执行许可，更不等于 GPU kernel 并行 |
| 支持单 host 提交线程、GPU0 primary context、经验证 eager GEMM | 上一轮 cuBLAS 报告与真实应用路径 | 所有对照保留相同 eager/FP32/TF32-off/单线程 autograd；放大形状仍先做 Native/Nixie 数值门 |

CUDA/WSL 官方指南当前版本是 13.4；其 Known Limitations 明确说明完整 managed-memory 功能与 CPU/GPU 同时访问受限、pinned host memory 可用量受限。这里用于确定探针前提，不替代当前设备属性测量。文档的旧 profiler 段落和软件支持表措辞不一致，因此 profiler 以本轮实际正对照为准。[NVIDIA WSL 指南](https://docs.nvidia.com/cuda/wsl-user-guide/index.html#known-limitations-for-linux-cuda-applications)

## 真实状态规模调节

复用已校验的 MNIST 数据，使用 `784→W→W→10` MLP、ReLU、FP32、Adam(lr=.001, foreach=False)、batch=128。每一参数实际参与 forward/backward/optimizer；两作业有独立模型、优化器、数据顺序与 seed。无需下载大模型或复制无参与计算的占位状态。其结果应称“放宽的 MNIST 训练容量表征”，不是生产级大模型外推。

参数量 `P=W²+796W+10`。参数、梯度和 Adam 两个 moment 的持久 FP32 状态下界为 `16P` 字节。首步还可能同时存在较大 Adam 临时量；预估值 `16P+4×largest_weight_elements+64MiB` 只用于提前拒绝危险启动，未含 Context/库/allocator 的全部开销，不是峰值实测。

| W | 参数量 | 持久状态下界 MiB | 预估峰值 MiB，未含全部开销 | 用途 |
|---:|---:|---:|---:|---|
| 4096 | 20,037,642 | 305.75 | 433.75 | 最低尺度语义和日志门 |
| 8192 | 73,629,706 | 1123.50 | 1443.50 | 中规模独占校准 |
| 10240 | 113,008,650 | 1724.38 | 2188.38 | 接近两作业安全共驻边界的候选 |
| 12288 | 160,776,202 | 2453.25 | 3093.25 | 两真实作业需求可能超过安全可用容量的候选 |
| 13312 | 187,805,706 | 2865.69 | 3605.69 | 只有前一层测量和 Host/SHM 余量允许时追加；不默认运行 |

这些数字由 `scripts/capacity_math.py` 计算，状态是 **PREDICTED**。先运行少量独占点，观察模式变化后再选正式点，不做盲目笛卡尔积。只增加 width 时仍是同一类后台应用；Pythia-14M 继续作为已验证的前台可选组合，不声称得到第二类真实应用容量泛化。

## 安全容量与进程编排

1. 每轮无实验 client 时记录物理 `NVML memory.free`、系统/display 使用、GPU UUID、WSL `MemAvailable`、swap 和 `/dev/shm`。固定 `C = 预先基线物理free − 1024MiB`；独占峰值定义为同一基线下采样物理占用增量，并同时保留 PyTorch allocated/reserved。使用区间和采样频率说明峰值误差。Nixie 的 CUDA memory-info 可能虚拟化，不能用它单独构造物理容量证明。
2. 外部最低 GPU free 1024 MiB、RAM available 1536 MiB；SHM 不超过 3 GiB、HostMem 不超过 512 MiB。每次扩大前重读资源，分配前预测检查；第一次任一 safety、数值、协议或进度失败即终止该升级链，保留结果。是否能安全达到上限由实测决定。
3. Native 先独占校准并保存精确输出。对于超安全容量的 Native 同时启动，记录 `NOT_RUN_SAFETY`/排队请求，不强制制造 OOM。容量准入/串行 Native 可完成相同总工作量，是必须的简单控制。不能把拒绝等同已测 OOM，也不能把 Nixie 成功等同 GPU 超物理显存容量的实际证明。
4. `capacity_worker.py --staged` 每层初始化前等待独立许可，控制器确认资源再写 `JOB.stage-N.allow.json`。第 4 阶段是 GO 后的首次完整训练更新，即梯度与 Adam 状态生成。
5. `--hold-after-first-step` 在 A 已有真实训练状态后暂停 Host 提交；A 保活并写 `JOB.first-step-ready.json`。再让 B 分阶段形成状态，Nixie 可迁出 A；待必要数值/资源门通过，写双方 `JOB.continue.json`，继续固定步数。这保证需求状态确实同时存在，避免 A 结束后才启动 B 造成假“超额”。准备/等待时间必须计入到达→完成指标，单列训练服务窗口。
6. 所有工作均为有限步骤，控制器只清理自身创建的进程组；watchdog 不负责把取消伪装成成功设备排空。禁止杀其他 GPU 用户、修改驱动、扩大 WSL RAM 或改机器全局配置。

压力横轴 `rho=sum(每作业独占峰值)/C` 是保守代理，独占峰值未必同时出现。只有时间序列显示实际需求和驻留、迁移字节、成功状态保留时，才能进一步陈述当轮有效容量。安全 C 的增加不等于物理 GPU 8151 MiB 的硬边界已被跨越。

## 正确性和工作量合同

新 worker 按层 CPU 初始化再搬到 GPU，CPU 数据保持 uint8，按 batch 转换。固定随机种子与单线程 autograd、确定性算法，TF32 关闭，Adam foreach=False，gradient storage 保持稳定。所有系统用完全相同新 worker；不能与旧 784→256→128→10 的结果直接比较。

每步记录 loss、已完成有效样本、耗时与 allocated/reserved；首步记录参数、梯度和 CUDA Adam storage 地址/大小。初始与最终模型+optimizer hash 每次只复制最多 8 MiB 到 CPU，避免整体 CPU 状态复制挤压 SHM。逐项比较全部 loss、初始及最终状态、准确率；数值门与协议/退出门分开。32/64 步为筛选用途，先记录准确率和学习曲线，再为正式实验冻结质量阈值；不根据候选结果调整阈值。

插桩全量 hash、逐步日志和 staging 有额外成本。因此独占/并发/迁移比较采用相同插桩设置，当前结果最多是受控表征，不直接声称生产吞吐或尾延迟提升。前台延迟须来自同到达轨迹，排队和失败均入分母；少量请求的 P99 只作探索值并列样本数。

## 需要的结果而非期待值

- 如果 `rho>1` 且 Nixie 仅保持少于 C 的实际驻留、两个真实作业输出完整一致，可报告**在所固定安全容量下，状态保留式运行成功**；同时给出 Native 简单排队的完成时间，不能只展示 Native 拒绝。
- 如果 `rho<=1` 即开始大量迁移，说明 4096MiB managed 阈值/策略在物理压力之前起作用；单列逻辑策略开销，不称真实容量收益。
- 如果 SHM/RAM 在达到目标压力前耗尽，准确结果是当前 pinned-memory/主机预算使高点 BLOCKED；低点仍有效，不扩大系统资源来“补成功”。
- 如果强简单容量准入更快或相近，保留负结果；容量可运行性与调度收益是两项结论。
- 若实际 physical-free 始终远大于安全余量，整卡压力验证仍未完成；不得以 rho 或管理预算本身补足这一证据。

本设计附 6 项 CPU 数学/安全门测试。新增可选研究时间片配置供公平 B3 对照：`NIXIE_RESEARCH_QUANTUM_MS=10|50|100|250`，只有现有研究 scheduler 开启时生效，默认 250ms。实现和 trace 共用 queue 内冻结的同一 duration，普通/Hybrid 代码路径一致；不是 G5 新机制。源码改动和 Rust 测试由主任务统一构建验证。
