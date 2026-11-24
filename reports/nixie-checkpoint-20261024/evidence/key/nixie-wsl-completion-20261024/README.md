# Nixie：WSL 退出修复、容量与设备执行验证

2026-10-24，Windows / WSL2 Ubuntu 22.04，RTX 5060 Laptop 7.96 GiB。

本轮直接在用户授权的 `/home/biubiu/Nixie` 执行。遵循[研究缺口与可行性验证执行书](reference/guiding-plan.md)，旧证据包和项目 `sources/` 保持只读；未使用 RTX 5090，未修改驱动或安装机器级依赖。

项目服务器 checkpoint1 作为历史证据接续，已核对摘要与原文件 receipt，见[继承记录](review/server-checkpoint1-inheritance.md)。这些记录不代表本轮已连接服务器，也不能替代尚未运行的服务器或 MPS 组合实验。

**当前研究判断为 INCONCLUSIVE，尚不进入 G5。** 支持范围内的真实应用正确性、分层迁移和退出取消已有实测证据；物理容量收益、跨进程 SM 同时执行及新机制的稳定端到端优势均未成立。失败、拒绝、证据不足与未执行计划点分别保留。

## 本轮结果

| 工作 | 实际结果 | 解释边界 |
|---|---|---|
| 两轮退出同步异常 | 新诊断捕获退出期间 CUDA 枚举返回码 4；修复后 5 轮真实应用回归通过 | 原两轮没有具体 CUDA 阶段日志，不能追溯填入相同错误码；失败取消不等于同步成功 |
| 退出期间迁移 | 自然退出覆盖已提交 D2H 失败后的死亡取消及尚未提交的取消；保留元数据、等待 OS 确认死亡、不提前开放执行 | 取消记录为零复制、不发布数据就绪；未进行主动 DMA 故障注入 |
| HostMem / Storage / SHM | 修复池记账与借还、读写失败时的部分元数据处理、复制完成前错误发布 ready，以及死亡候选准入边界 | 不声称任意 I/O 故障已具备完整事务恢复；新分支的 CPU 与 GPU 覆盖分开统计 |
| 两训练容量对照 | 新监测组 Nixie 12/12 通过；Native 9 次通过、3 次启动前安全拒绝 | 安全拒绝不是实际 OOM；两个宽度的 12 点不补作原三宽度 18 点完成 |
| 较大状态迁移 | W12288 两训练 32 步、约 4.79 GiB 完整真实训练状态的可行性门通过；观察到 HostMem 与磁盘迁移 | 此轮端到端约 159.33 秒；不能据此声称吞吐优势或整卡物理超额 |
| Native 缓存对照 | 3 轮保留模型、梯度、Adam 状态及存储身份，释放约 886 MiB 闲置缓存；结果全部一致 | 说明“保守准入拒绝而 Nixie 能运行”不足以证明容量收益；该控制的计算仍是串行 |
| 前台与两后台混合 | 原生 24 请求新组 12/12 通过；Nixie 的 24、48 请求观察窗口均未覆盖两个完整训练状态 | 两次 Nixie 计算、退出码与迁移顺序通过，但独立实验覆盖为 INCONCLUSIVE，不能当作完整混合压力实验成功 |
| 设备活动 | CUPTI 13.3 的五种配置、15 轮正负对照均有有效活动与数值结果 | 两进程长 kernel 存续区间可相交；短进度样本没有观测到交集，跨进程独立误差界不足，SM 同时执行仍 UNKNOWN |

退出诊断与修复细节见[退出审计](review/exit-sync-audit.md)、[死亡迁移取消](review/dead-owner-transfer-cancellation.md)、[后端修复审查](review/backend-readiness-independent-review.md)。设备结果见[执行审计](review/01_execution_audit.md)及[重叠结果](review/overlap-results.md)。

应用范围为小型 Pythia-14M 推理与真实 MNIST 训练，覆盖完整 token/logits、逐步 loss、模型和 Adam 状态验证；这仍是受控应用可行性研究。当前验证路径为 eager FP32、单 Host 提交线程及 primary context；不能外推任意 cuDNN、CUDA Graph、编译执行或未拦截的 CUDA 路径。

## 同版本容量计时

以下为相同构建和 PERSISTENT_NVML_V2 监测下的仪器化探索计时，单位秒，每格 3 次新进程运行的中位数。每轮均为两个真实 MNIST MLP 训练任务、各 64 个有效优化步骤，包含排队、初始化、评估和完整结果哈希；不能与旧监测组计时混合。

| 模型宽度 | Native FIFO | Native 并发 | Temporal（1 许可） | Hybrid（2 许可） |
|---|---:|---:|---:|---:|
| 8192 | 13.503 | 12.551 | 16.036 | 15.413 |
| 10240 | 17.076 | 3 次安全拒绝 | 27.597 | 35.188 |

这些点没有显示 Nixie 相对 Native FIFO 的端到端时间优势。Temporal 与 Hybrid 都固定采用先前等预算探索选出的 250ms 参数；不声称它是当前监测组的最优参数。原生可用容量 `C = 初始物理空闲 − 1 GiB` 与 Nixie 的 4096 MiB managed VMM 预算不是同一物理硬上限，详见[预算口径](review/capacity-budget-semantics.md)。

可直接查看[容量图（PNG）](analysis/final-capacity-v1/figures-layout-v4/CAPACITY_V2_SUPPORTED/capacity-v2-completion.png)、[容量图（PDF）](analysis/final-capacity-v1/figures-layout-v4/CAPACITY_V2_SUPPORTED/capacity-v2-completion.pdf)、[完整结果说明](review/final-capacity-characterization.md)、[全部实验分母](analysis/final-capacity-v1/cohort-denominators.json)与[证据索引](evidence_index.csv)。图中的失败或未测点没有补画预期曲线；早期布局版本保留，新布局不改变数据。

较高 W12288 正式点在原监测、独立查询及预初始化查询方案下分别遇到监测超时或结果过期。最后一版 NVML 调用本身很快，但父进程后续处理使读数超过预定 3 秒新鲜度上限，准确原因仍未细分。没有放宽安全阈值或将旧读数当作新读数；高点及三任务升级保持 `BLOCKED_MONITOR_PRECONDITION`。详见[监测审计](review/nvml-persistent-monitor-audit.md)。

## 混合应用观察窗口与优先级归因

24 请求 Nixie 轮 `20261024-052829-705276` 中，前台在到达后 20.622 秒完成，两个完整训练状态在 21.684、25.962 秒才建立。新的独立 48 请求 burst 轮 `20261024-053707-124986` 中，前台仍先完成，两个训练状态随后才建立。原始 PASS 指计算正确，独立 INCONCLUSIVE 指目标观察窗口缺失，两者同时保留。

追踪显示，第二轮后台的一次 20 MiB 内存/yield 请求等待约 41.337 秒，直到 interactive 前台退出才被选择；随后明确记录显存足够、无需迁移。现有策略的空槽和老化路径不覆盖该低优先级内存/yield 请求。延长前台窗口也延长了等待，不能仅把原因归为请求时长不足。按预定规则，48 请求正式 Native/Nixie 两组共 24 个计划点未执行。

另以固定 48 请求、相同时间表和工作量执行了两项相同优先级归因诊断，只改变后台优先级，不修改 runtime。Hybrid 轮 `20261024-054643-288046` 全部检查通过：两个完整训练状态在到达后约 4.890、9.673 秒建立，共同状态窗口为 10.617872886 秒，期间有 9 个请求的实际服务区间相交。这支持所观测配置的优先级阻塞归因，不是普遍修复或性能提升证明。

Temporal 轮 `20261024-054759-914332` 因主机可用内存降至 1,563,041,792 字节，低于固定的 1,610,612,736 字节门限而安全中止；当时 GPU 仍空闲 2,050,936,832 字节。应用未完成，原失败及所有退出码保留；后端顺序 PASS 不改变整轮 FAIL。该诊断组整体为 FAIL，不计入性能排名，不补充上述 24 个未执行点。详见[精确优先级归因](review/mixed-priority-yield-attribution.md)。

对应[状态生命周期图](analysis/phase-readout-final-v2/mixed-lifetimes-attribution-final.png)、[容量阶段拆分图](analysis/phase-readout-final-v2/capacity-phases-final.png)及[阶段与终止审计](review/final-phase-terminal-audit.md)保留初始化、训练、评估/哈希和退出的区别。Host 时间线不能当作设备关键路径或因果耗时分摊。

## 研究范围与仍未解除的条件

- 原版固定 HEAD 构建受 variadic open ABI 兼容性阻塞；当前修复版本不能冒充原版 Nixie 基线。
- 当前隔离 MPS 探测未建立有效 server/client；不能声称已测 MPS 与迁移组合，也不能泛化为所有 WSL 均不支持。
- UVM 属性与原 TGS 运行前提尚未满足，VMM 可用不代表支持需求分页。
- 直接只暂停 victim 仍缺依赖集合、选择性暂停协议和独立检查器，不能删除全组保护来补出 PASS。
- Quilt 精确期刊全文仍有来源阻塞；同题博士论文的审计不能替代已确认的期刊版本。
- 混合应用的重复到达轨迹、稳定尾部统计、强基线和第二种负载仍不足。修复与可行性通过不自动构成新颖性或论文主线。

这些条件不全由一张 RTX 5090 自动解除。逐项状态见[计划覆盖](review/plan-coverage.md)、[研究判断](review/research-decision.md)与[验收覆盖](review/acceptance-coverage-draft.md)。

## 证据、源码与恢复

仓库 HEAD 为 `eebf5839a869041e8ee2f342775b4b3041ab2fd0`，已有 dirty 改动保留。最终构建 `20261024-044351-008621` 与[源码快照](source-dead-admission-fixed/)关联；快照含 diff、未跟踪源码及哈希。每次运行保留实际命令、环境、原始任务与 daemon 日志、真实退出码、完整结果、独立验证及监测身份。

- `capacity-runs/`、`mixed-capacity-runs/`、`cache-capacity-runs/`：原始应用实验。
- `direct-monitor-cohorts/`：冻结的顺序、实际尝试、完成状态、监测记录和未执行分母。
- `analysis/`、`review/`：派生数据、图、独立审查及覆盖边界。
- `scripts/`：实际执行与只读分析脚本；原阶段脚本或验证版本保留在对应快照。
- [最终环境检查](final-state.json)：普通 daemon、空客户端列表、共享内存名称、当前运行二进制与源码匹配。
- [最终 CPU 校验](final-cpu-validation.json)：全部证据检查器与监测、聚合边界测试结果。
- `evidence-file-manifest.json`：包内逐文件 SHA256；相邻 `nixie-wsl-completion-20261024-seal.json` 记录最终 ZIP 哈希及逐成员校验。

普通 daemon 的恢复配置为 SHM 128 MiB、HostMem 基础 256 MiB、`g:0.5`、关闭自动预取，研究/事件追踪/突发池覆盖开关关闭，`LD_LIBRARY_PATH=/usr/lib/wsl/lib`。普通模式默认另有 1024 MiB HostMem burst，状态显示总容量 1.25 GiB 是预期行为；研究轮使用显式 burst=0。

最终 CPU 校验 **395/395 通过**，执行前后 161 个 Python 脚本哈希一致；这是工具与协议边界测试，不增加 GPU 实测覆盖。环境检查确认仅有普通 daemon、客户端数 0、共享内存未被 unlink，当前运行二进制与构建及 31 个源码快照文件一致。最新死亡候选准入保护的实际 trace 命中仍为 0，其新增分支保持 CPU 覆盖标签，不能借其他死亡迁移取消事件充作 GPU 覆盖。

封装保留一个已说明的旧路径复制失误：canonical 的 `scripts` 是普通文件，而执行脚本一直位于 Windows 镜像目录。该普通文件按哈希保存到 `packaging-preserved-canonical/scripts.raw-file`，不覆盖实际脚本目录；双端不同版本也分别保留。详见[路径审计](review/canonical-scripts-path-collision.json)。旧 cuBLAS 证据包封存哈希在新包封装时再次核验。
