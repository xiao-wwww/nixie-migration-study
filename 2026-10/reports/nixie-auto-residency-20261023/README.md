# Nixie 后续研究执行记录：自动驻留预算与成本感知调度

本阶段共 89 个真实运行记录，独立复核 87 PASS、2 FAIL。失败记录保留，未改写为通过。计划书仍有未验证部分，不能据此宣称全部研究完成。

## 已实测的范围

在用户的 WSL2 Ubuntu 22.04、RTX 5060 Laptop、PyTorch 2.9.1+cu128 环境直接执行。未安装系统依赖，未修改驱动，未提交或推送代码。上阶段的双进程注册、Task1=1024/Task2=2048，以及诊断 GPU→SHM→HostMem→SHM→GPU 全量校验仍见前一证据包。本包是在其基础上增加的实验。

原有 `g:0.5` 是每进程逻辑分配上限。本轮另加显式 opt-in 的 `NIXIE_RESIDENCY_BUDGET_MIB`，约束跨进程、每物理 GPU 的大块 VMM handle 驻留总量。它不包含所有原生 CUDA 分配和上下文开销，不能称为物理整卡显存超配。测试保留至少1GiB物理空闲余量。

224MiB预算下，两项128MiB逻辑WSS的 OSR=256/224≈1.143；三项96MiB为288/224≈1.286。实际准入包含PyTorch管理池等额外 handle，用串行化准入事件核验；跨进程 `status` 快照非原子，不能替代准入证明。所有通过且带显式预算的实验，成功 GPU→SHM 合计 61,960,355,840 bytes、SHM→GPU 合计 58,963,525,632 bytes，取消操作不计入成功字节。

迁移由分配与运行许可请求触发，没有人工 prefetch/evict 命令；这证明新增驻留预算原型在这些负载上自动迁出和恢复。默认原始 Nixie 在自然物理显存压力下的同等行为仍未证实。

## 固定工作量基线

每任务128MiB、300次更新，输入、随机种子、轮询间隔保持一致。每配置五轮。完成时间从共同 GO 到最后完整校验完成，排除进程启动。Native single与dual总工作量不同；等任务数配置之间才可直接比较。

| 配置 | 重复/通过 | 完成耗时中位数(s) | 总吞吐(iter/s) | 单次操作最大等待中位数(ms) |
| --- | --- | --- | --- | --- |
| fixed-native-single | 5/5 | 3.599 | 83.35 | 24.8 |
| fixed-native-dual | 5/5 | 3.669 | 163.52 | 26.6 |
| fixed-default-nixie-dual | 5/5 | 7.298 | 82.21 | 3725.2 |
| fixed-cap512-dual | 5/5 | 7.354 | 81.59 | 3735.6 |
| fixed-cap224-dual | 5/5 | 7.404 | 81.04 | 3771.4 |

该小负载中，默认Nixie双任务总耗时约为Native双任务两倍。不能把增加迁移原型后仍正确运行解释成吞吐提高。操作P95会漏掉少数长时间暂停，因此保留最大值和总完成时间。有限任务Jain按任务完成率计算，不等于稳定运行时的SM份额公平性。

## 交互与批处理混合负载

交互任务64MiB、20次请求、请求间隔200ms；批处理128MiB、5000次更新、间隔1ms。Nixie分别固定为interactive和batch优先级。每配置三轮，属于pilot；20个请求不足以稳健报告P99。

| 配置 | 重复/通过 | 请求P95中位数(ms) | 批处理吞吐中位数(iter/s) |
| --- | --- | --- | --- |
| mixed-native | 3/3 | 1.261 | 449.47 |
| mixed-default | 3/3 | 3.489 | 354.45 |
| mixed-cap512 | 3/3 | 3.808 | 351.06 |
| mixed-cap224 | 3/3 | 19.785 | 322.72 |

这些结果显示压力下迁移会增加交互延迟；没有观察到新增预算原型普遍改善延迟或吞吐的证据。

## 切换时间分解

三轮224MiB双任务时间线中，工作阶段且含实际迁移的切换共有 15 次。切换CPU耗时中位数 24.931ms，迁移任务区间 23.844ms，Enable RPC 0.299ms。工作阶段内核许可阻塞中位数 2132.743ms，其中选中之前等待 2107.227ms，选中到CPU恢复 24.855ms。

全部使用实际 CLOCK_MONOTONIC。Disable与迁移准备可能重叠，不能直接相加；迁移区间含RPC与同步，不是独立DMA时间。CPU许可恢复不等于设备首个内核执行，设备首内核时间仍为未测。

## Research A：分配规模与物理buffer数量的成本模型

训练集固定为上阶段13个诊断运行，按整个运行留一验证；本阶段自动迁移是独立外部验证，没有用测试集重新拟合。预测目标是逐buffer成功操作时间之和，不是应用关键路径。

| 验证集 | 方向 | 模型 | 样本数 | WAPE(%) | MAE(ms) |
| --- | --- | --- | --- | --- | --- |
| leave_run_out | gpu->shm | bytes_only | 13 | 58.71 | 13.62 |
| leave_run_out | gpu->shm | allocation_aware | 13 | 12.38 | 2.87 |
| leave_run_out | shm->gpu | bytes_only | 13 | 54.97 | 13.73 |
| leave_run_out | shm->gpu | allocation_aware | 13 | 8.18 | 2.04 |
| automatic_before_policy | gpu->shm | bytes_only | 28 | 64.77 | 45.52 |
| automatic_before_policy | gpu->shm | allocation_aware | 28 | 13.28 | 9.33 |
| automatic_before_policy | shm->gpu | bytes_only | 25 | 68.60 | 56.90 |
| automatic_before_policy | shm->gpu | allocation_aware | 25 | 11.94 | 9.91 |
| research_b_policy_holdout | gpu->shm | bytes_only | 95 | 57.28 | 53.24 |
| research_b_policy_holdout | gpu->shm | allocation_aware | 95 | 10.23 | 9.51 |
| research_b_policy_holdout | shm->gpu | bytes_only | 90 | 51.26 | 53.21 |
| research_b_policy_holdout | shm->gpu | allocation_aware | 90 | 6.06 | 6.29 |

所有模型输出明确标为 PREDICTED，实际目标为 MEASURED。HostMem方向未显示一致改善，见完整CSV。该模型尚无热度、生命周期和重用距离特征，也不是新的迁出策略。

## Research B：真实调度器对照与消融

三任务各96MiB、400次更新；每轮一个many-small、两个few-large，轮换many-small所属任务编号。每策略六轮。系数在实验前由旧训练集冻结，顺序使用固定随机种子。所有实验调度器使用相同250ms cooldown；fifo为时间片控制，bytes用字节成本排序，allocation加入物理buffer数量，allocation-no-aging移除老化。带老化的策略使用20ms/秒等待奖励、1500ms超时提升；受CUDA/RPC响应影响，配置阈值不是硬实时保证。original保留原调度器的原始cooldown，native提供相同工作量的外部对照。

| 策略 | 重复/通过 | 完成耗时中位数(s) | 迁移量中位数(MiB) | 最长内核许可等待中位数(ms) | 有限任务Jain中位数 |
| --- | --- | --- | --- | --- | --- |
| fifo | 6/6 | 9.781 | 5260.0 | 739.1 | 0.998 |
| allocation | 6/6 | 9.191 | 3106.0 | 1676.6 | 0.983 |
| allocation-no-aging | 6/6 | 8.845 | 1321.0 | 6043.0 | 0.967 |
| bytes | 6/6 | 9.119 | 2781.0 | 1638.9 | 0.959 |
| original | 6/6 | 8.729 | 285.0 | 5947.6 | 0.820 |
| native | 6/6 | 3.049 | 0.0 | - | 0.992 |

本机六轮中，allocation相对相同时间片fifo的迁移量中位数减少 40.95%，完成时间中位数缩短 6.03%；但每轮最长内核许可等待的中位数从 739.1ms 升至 1676.6ms。no-aging为 6043.0ms。Native的“-”表示没有Nixie运行许可阻塞测量。allocation没有优于bytes-only的完成时间，也没有比原始长时间片策略更快；收益取决于选择的对照与目标，不能宣称全面改进。

模型仅估计 incoming off-GPU H2D service，未包含victim迁出、额外层级跳转或完整切换成本。比较original与fifo包含时间片变化；成本排序必须与同时间片fifo比较。迁移字节减少不自动代表完成时间、尾延迟或公平性改善。六轮小规模固定负载只能刻画本机条件，不能推出服务器或大模型收益。

## 失败、修复与复核

| 失败轮次 | 保留原因 |
| --- | --- |
| 20261023-024248-860494-auto-cap224-repeat-1 | failed_copy;background_cuda_error_or_panic;Failed copy events;Sampled managed residency exceeded budget |
| 20261023-032311-545899-research-b-allocation-no-aging-r1 | background_cuda_error_or_panic;Background child panic/CUDA error |

第一次原型重复在任务结束后出现CUDA上下文销毁时的后台panic/RPC失败；已增加上下文结束、实际进程消失与取消传播处理。Research B最初的no-aging轮在最终校验后出现event销毁/内存释放的DEINITIALIZED警告，该轮仍保留FAIL；后续将清理中的上下文销毁正确传成AlreadyFreed取消，停止后续CUDA清理并在释放元数据锁后清理驻留。其他CUDA错误仍报告失败，不伪造复制成功。整个v2对照在相同最终二进制上重新执行。

本阶段最终编译通过；common七项、迁移取消一项、调度十三项测试通过，其中调度包含成本排序、优先级、老化和FIFO控制的检查。通过实验还逐项检查完整数据校验、退出码、后台错误、迁移失败、取消时间以及驻留预算，不能只看退出码0。

## Gate与后续实现

| 项目 | 当前真实状态 |
| --- | --- |
| Gate0 正确性/注册 | 已通过；原始双矩阵及新负载完整校验 |
| Gate1 实验工具与时钟 | 日志、资源采样、CPU切换分解已实现；设备首内核未测 |
| Gate2 受控压力 | 新增全局managed residency预算原型已验证；默认自然物理压力未证实 |
| Gate3 迁移通路 | 前阶段诊断四方向已验证；本阶段自动GPU↔SHM已验证；自动HostMem压力未证实 |
| Gate4 对照 | 五轮固定基线、三轮混合pilot、六轮调度对照已完成；本机小规模范围 |
| A | 成本预测原型与独立验证已完成；热度/生命周期迁出策略未实现 |
| B | 可关闭的真实调度原型及消融已完成；不宣称普遍性能收益 |
| C | 源码与离线容量审计已完成；Hybrid runtime尚未实现或验证 |

C的具体实现条件与源码快照见 `research-c/feasibility.md`。现有单活跃PID模型、提交许可与实际CUDA调用之间的交错窗口、capture TODO和同步错误传播都必须先处理，才能把共同驻留扩展成可迁移的多活跃组。离线候选组合不等于实际设备并发。

## 环境交接与证据

已恢复普通daemon：PID 293937，128MiB SHM、256MiB HostMem、`g:0.5`、auto-prefetch=false；驻留预算、诊断迁移、成本调度和事件追踪实验开关均关闭。确认只有一个daemon、共享内存名有效、没有残留注册任务。源码修改保留在工作树，无commit/push。

完整patch（包含新增未跟踪Rust文件）及逐文件SHA256在 `source-final/`；每次构建和每轮运行均保留二进制/工作负载哈希、两或三任务日志、退出码、daemon记录和资源采样。`file-manifest.json`与同目录外的ZIP manifest供校验。旧诊断训练原始证据保留在前一包 `nixie-research-20261023-evidence.zip`，SHA256为955dee4662a04cfe20fff6c4a9f7ddc37b2a4845d6f95e12513029f10a3b2b41；本包另含训练特征表和预测表。
