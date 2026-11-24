# 指导计划覆盖矩阵：实际进展与准确缺项

2026-10-24，PERSISTENT_NVML_V2 两个支持宽度的正式容量组已完成；高点监控与固定混合窗口各自触发预定停止条件。DONE表示对应有限范围有证据；FAIL保留实际失败；BLOCKED明确平台、协议或来源缺项；G4-gated仅用于新研究机制。**不能把准确的阻塞边界概括为“只剩5090”。** 原计划为`../reference/guiding-plan.md`；旧gap-study、cuBLAS包和项目sources均只读。

## G0–G5

| 项目 | 实际状态/证据 | 剩余边界 |
|---|---|---|
| G0 环境、来源、版本 | DONE：运行前及逐run身份；`inventory/`、`env/`、metadata/build | 普通daemon已恢复；最终源码/文件manifest与ZIP状态见根封存收据，可变current指针不能替代逐run身份 |
| G1 两轮退出同步异常 | DONE：诊断复现枚举阶段CUDA码4，修复后5轮真实应用回归PASS；`exit-sync-audit.md` | 旧两轮没有原始码，不能回填；OS-dead取消不是同步成功 |
| G1 迁移死亡取消 | DONE：源码、CPU反例及GPU自然分支；tuning第5轮有1 submitted D2H和1 unsubmitted取消，`tuning8-terminal-audit.json` | copied_bytes=0/data_ready=false，严格失败保留；不是泛化豁免CUDA/cuBLAS错误 |
| G1 HostMem/Storage/SHM ready | DONE：局部修复、独立审查、W12288高点035903 source/独立/backend全PASS | 原RAM越线、Unexpected ready、D2H退出失败保留；不外推任意IO失败或全生命周期安全 |
| G1 旧49.67%归因 | DONE：两批各30轮固定旧版本因子实验继承 | 无迁移已有近50%；去停留差异缩小但未消失，不能全归sleep或迁移/SM并行 |
| G1 设备执行重叠 | DONE：CUPTI13.3正式15轮五配置正负对照；`overlap-results.md` | 两进程kernel存续区间可相交，短进度样本交集0；独立跨进程时钟误差界不足，SM同时执行UNKNOWN |
| G1 MPS | DONE：隔离工具/最小探测；有效组合BLOCKED_CURRENT_STACK | control退出33、无server/client；成功cuInit也有相同loader消息，不能据此确定根因或概括所有WSL |
| 项目服务器checkpoint1 | DONE：只读历史摘要与聊天导出receipt继承，旧摘要hash核对一致；[继承及本轮应用](server-checkpoint1-inheritance.md) | 用户粘贴RTX5090 Native+MPS kernel区间重叠，原始nsys/PID映射仍缺；本轮未连接服务器、不补WSL或Nixie+MPS兼容证明 |
| G2 文献 | DONE：七项逐章审计继承、同题PAGRUS博士论文补查；exact Quilt journal BLOCKED_SOURCE | 期刊403证据保留；博士论文不能冒充已确认同版期刊全文 |
| G2 真实应用 | DONE：6个typed cuBLAS入口、Pythia14M/MNIST/checkpoint、小应用和宽MLP真值 | 单host、primary context、eager FP32边界；任意CUDA/cuDNN/Graph未覆盖 |
| G3 Native容量对照 | DONE：旧监控36行30PASS/6安全拒绝；新V2两宽度12行9PASS/3安全拒绝，phase051019 completion PASS | NOT_RUN_SAFETY不是OOM；旧solo继续作数学真值，旧/新监控耗时不混池 |
| G3 cache-aware控制 | DONE：3个fresh-process重复全PASS；释放886MiB inactive cache，全部状态/梯度hash及24个storage身份不变 | 真实状态3.368GiB共存，A hold→B完成退出→A继续，为应用协作串行compute；不混入64step性能 |
| G3 大状态可行性 | DONE：035903 W12288两job32step全数值一致、分层迁移 | 真实状态5,144,838,464B约4.79GiB，不等于两独占峰值约7.65GiB；GPUfree最低2,011,168,768B；159.333s含长eval/hash尾部，无吞吐优势结论 |
| G3 短暂/持续容量边界 | DONE：pair生命周期/显式hold；三jobBLOCKED_MONITOR_PRECONDITION，runner仅CPU_READY | 最终V2 W12288高点combined_query_stale安全取消，按预定规则停止升级。三job7,717,257,696B状态未GPU执行；不放宽门限/deadline，也不把它归为仅缺5090 |
| G3 单作业上界 | DONE：Native W13312 solo32step PASS，单列额外校准 | Nixie W13312未测；4096MiB为源码实验guard，非硬件极限 |
| G3 公平时间片调参 | DONE：旧监控8候选各跑一次，10/50/100/250ms，两策略均选250ms | 第5轮原schema FAIL保留，显式v2校正不增字节/coverage；新组250为预先固定参数，不冒充新监控重新调优 |
| G3 正式pair计时 | DONE：新V2 W8192/W10240 Nixie12/12 PASS、phase051423 completion PASS；旧18点仍4PASS+2FAIL/12未执行，V1/V2高点各FAIL | 新12点不补作原三宽度18点完成；W12288 BLOCKED_MONITOR_PRECONDITION。同版本完成时间未显示Nixie相对Native FIFO优势，见[最终容量结果](final-capacity-characterization.md) |
| G3 前台+后台同到达 | DONE：旧Native12、新V2 Native24-request12均PASS；新V2 Nixie24首轮source PASS但独立INCONCLUSIVE，phase FAIL 1/12；48-request pilot FAIL 2/2 | 固定窗口缺前台服务与两完整训练状态共存；后续48-request正式24点BLOCKED_WINDOW_PRECONDITION、0执行。后台seed20/21复用调参，非held-out；额外同优先级两例仅probe，不解封原分母或作性能排名 |
| G3 优先级归因诊断 | DONE：同优先级两例phase FAIL 2/2；Hybrid全验证PASS、10.617872886s共同状态窗口且9请求服务相交；Temporal因RAM安全线取消 | 原source/独立FAIL保留，backend顺序PASS不等于应用完成。两例只解释准入/资源边界，不补混合正式性能，也不证明SM共驻 |
| G3 A/B关键路径 | DONE：[最终phase/终止审计](final-phase-terminal-audit.md)，43attempt保留，33正式合格点为capacity21+Native mixed12；其余拒绝/失败/probe排除性能 | 初始化/hold/steady/eval/退出分列；Host区间并集不等于device时长或严格因果分摊，首kernel无CUPTI仍UNMEASURED；同优先级单例不进入formal |
| G4 | INCONCLUSIVE；`research-decision.md` | 可行性和修复成功不自动建立相对强基线的稳定剩余差距 |
| G5 | G4-gated：未进入 | bug修复、API覆盖、参数和监控隔离不作为新系统贡献 |

## B0–B7

| 基线 | 状态与准确解释 |
|---|---|
| B0 Native独占 | DONE：小应用/宽MLP真值、18个64step solo、额外W13312；旧时间不并入新monitor统计 |
| B1 Native多进程 | DONE：旧安全点及6次拒绝，新V2两宽度9PASS/3拒绝。FIFO和cache-aware控制防止把静态拒绝误称物理收益 |
| B2 原版固定Nixie | BLOCKED_COMPATIBILITY：独立原HEAD在variadic open ABI构建失败，`baseline-original/build.log`；原checkout未改，当前修复版不是原版论文baseline |
| B3 同协议Temporal | DONE：等预算调参、新V2两宽度各3重复；严格混合性能对照BLOCKED_WINDOW_PRECONDITION。max_active=1与B6同binary、managed预算、池配置；同优先级诊断不替代正式混合 |
| B4 MPS+简单准入 | BLOCKED_CURRENT_STACK：有效MPS未建立。无MPS Native FIFO已完成，不能改名成完整B4 |
| B5 MPS+整进程迁移 | BLOCKED_CURRENT_STACK：未执行VMM/同步/迁移组合，不能声称击败未测组合 |
| B5 直接victim-only | BLOCKED_PROTOCOL：缺共享handle/IPC/peer/回调依赖集合、选择性暂停状态机和独立checker；不能删除全组guard冒充实现。它是未完成强基线，不偷换成G5，也不只是缺5090 |
| B6 Hybrid全组暂停 | DONE：correctness、高状态迁移、调参、新V2两宽度各3重复；严格混合性能对照BLOCKED_WINDOW_PRECONDITION。max_active=2，三注册不等于三执行许可或SM共驻 |
| B7 TGS/UVM | BLOCKED_PLATFORM/ARTIFACT_REQUIREMENTS：managedMemory=1、concurrentManagedAccess=0、pageableMemoryAccess=0；VMM=1不证明需求分页。作者legacy artifact未获本机适配证明，未安装系统依赖或重写近似后冒用名称 |

## 公平性、预算和完成口径

Native operational `C=该run baseline NVML free−1GiB`通常约5.1GiB。Nixie4096MiB统计VMM handles，另有非managed内存和384MiB/client预判allowance；不是同一物理hard cap。源码64–4096MiB偶数guard也限制大块申请的单PID逻辑准入；不能称最佳全局cap或GPU硬件边界。见`capacity-budget-semantics.md`。

DIRECT_NVML_V1的043343高点发生query_timeout，并暴露退出候选已无client的调度边界。该局部修复独立审查、044351统一构建后，PERSISTENT_NVML_V2以预初始化独立进程逐请求取得新鲜读数，保持3s上限及GPU1GiB/RAM1.5GiB门限；原sampler继续观测。最终050624高点仍因combined_query_stale安全取消，backend顺序检查PASS不改变source FAIL。按预定规则W12288及三job已BLOCKED_MONITOR_PRECONDITION，不再高压力重试。后续独立W8192/W10240 Native12行计划包含FIFO6、并发低点3及高点并发安全拒绝3；Nixie12行已全部通过；新mixed24请求Native12通过、Nixie1/12覆盖不足；48请求pilot失败后24正式点阻塞；同优先级两例独立诊断不混入性能。每run保存`monitor-identity.json`，按其hash和runner/sampler/build/worker隔离统计。原36 Native、8调参、6正式attempt、12 Native mixed、cache、两代监控probe及profiling保留各自组，不混池。

正式容量两个支持宽度已完成；固定混合窗口未满足预定先决条件，停止而非反复延长到PASS。最终汇总、图、目录索引与准确分母见[容量/混合结果](final-capacity-characterization.md)。三job保持未执行阻塞；BLOCKED_MONITOR_PRECONDITION、BLOCKED_WINDOW_PRECONDITION、BLOCKED_SOURCE、BLOCKED_PLATFORM、BLOCKED_PROTOCOL和G4-gated均保留，不能概括“除了5090全部验证通过”。环境恢复、统一源码/文件manifest及ZIP由根入口记录。所有成功、失败、拒绝、取消、超时及未执行计划点分别列出。

