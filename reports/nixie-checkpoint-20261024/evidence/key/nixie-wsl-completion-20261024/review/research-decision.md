# G4 研究差异与推进判断

**当前决定：INCONCLUSIVE；G5不进入。** 本版纳入真实退出/迁移修复、WSL设备跟踪、Native加强控制、完整八点调参及所有正式容量/固定窗口停止结果。原CLI正式组、直接NVML V1和PERSISTENT_NVML_V2高点均未通过监控门；高W12288及三job已BLOCKED_MONITOR_PRECONDITION。新V2两宽度容量组已完成：Native9PASS/3拒绝、Nixie12PASS，两phase completion PASS；完成时间未显示Nixie相对Native FIFO优势。混合24及48请求Nixie计算正确，但未覆盖目标三状态窗口；48正式24点BLOCKED_WINDOW_PRECONDITION。不能把受支持范围完成写成原三宽度矩阵完成或“只差5090”。

**真实观察。** 诊断复现把同类退出故障定位到context sync之前的CUDA枚举码4。五轮修复后真实应用回归全PASS，失败同步仍保留，OS-dead取消没有后续Enable/DMA授权。HostMem计额、Storage失败时源metadata、SHM ready顺序缺陷分别修复后，W12288双训练32step门实现全loss/模型Adam一致、约4.79GiB真实状态共存和HostMem/Storage迁移。159.333s端到端含很长eval/hash尾部，不能称吞吐优势。[退出审计](exit-sync-audit.md)、[后端独立审查](backend-readiness-independent-review.md)、[实际关键路径](criticalpath-v2-independent-audit.md)

第5个调参run自然覆盖1次submitted D2H失败后OS-dead取消和1次同死PID剩余无RPC取消，均zero-copy/no-ready。适配只处理原schema无法表达的未提交取消；原独立FAIL与显式v2PASS并列，归因成功字节不变，完整模型/Adam双向storage覆盖仍INCONCLUSIVE。不能把该top-level PASS解释为取消DMA成功或完整状态搬移覆盖。[实测终止分支](tuning8-terminal-audit.json)、[适配独立复核](storage-terminal-independent-review.md)

旧v3两批各30轮因子实验显示无迁移且有5ms停留时已近50%改善，去停留后差异缩小但未消失，旧49.67%不能单独归迁移或全部归sleep。WSL本轮CUPTI15轮五配置正负对照全部有有效数值和activity；两进程kernel存续区间可相交，短进度样本交集0，跨进程GPU插值误差无独立上界，SM同时执行仍UNKNOWN。[旧归因](../../nixie-gap-study-20261023/02_attribution.md)、[设备结果](overlap-results.md)

**容量控制改变了可提出的主张。** Native36行30PASS/6安全拒绝，拒绝基于sum solo peaks，没有测OOM。三轮W10240 cache-aware Native控制保留所有模型/Adam/梯度hash和24个storage身份，释放886MiB inactive cache，真实状态3.368GiB共存、全数值一致。计算串行，但足以说明“Native静态拒绝而Nixie能跑”不能独自证明物理容量优势。双W12288真实状态4.79GiB不是独占峰值和约7.65GiB；三job7.187GiB真实状态点尚未执行。[cache控制](cache-capacity-results.md)、[预算口径](capacity-budget-semantics.md)、[三job设计](three-job-capacity-pilot-design.md)

新V2同版本、同监控、各3个独立seed对的完整完成时间中位数：W8192 Native并发12.551s、FIFO13.503s、Temporal16.036s、Hybrid15.413s；W10240 FIFO17.076s、Temporal27.597s、Hybrid35.188s，并发3次启动前安全拒绝。计时包含初始化、排队、hold、评估与完整hash，只作仪器化描述性结果；不能减去这些成本再声称端到端收益。Hybrid也未在两个点一致优于Temporal。全部点与分母见[最终容量结果](final-capacity-characterization.md)。

**混合窗口负结果。** 新V2 Native24请求12次通过；Nixie首个24请求source PASS但前台完成早于两份完整训练状态建立，独立INCONCLUSIVE，phase在1/12停止。预声明48请求pilot仍出现同样覆盖缺口，Native参考和Hybrid共2轮source PASS不改变phase FAIL；后续Native12+Nixie12的24个正式点未执行并保留分母。trace显示后台一次20MiB memory/yield请求等待约41.337s直到interactive前台退出，随后记录无需迁移。现有空槽/aging不覆盖该低优先级yield请求；延长窗口同时延长等待，不能只归为请求窗口太短。额外同优先级两例是配置归因probe，不解封原计划、不作为性能排名，也不是新机制贡献。

同优先级诊断的Hybrid全验证PASS，出现10.617872886s完整训练状态共同窗口，与9个前台请求服务区间相交；支持上述配置/准入归因。但Temporal的主机可用RAM降至1,563,041,792B，低于1.5GiB安全线而取消，source/独立FAIL；两例phase FAIL，均不进入性能汇总。一次窗口成立不能证明稳定SLO、物理容量优势或SM共驻，更不能用未完成Temporal进行速度对比。未因诊断成功延长原窗口或恢复24个被阻塞正式点。

Native `C≈baseline free−1GiB`和Nixie4096MiB managed VMM预算不是同一物理hard cap。八候选等预算调参两策略均选250ms。旧监控正式18点仅尝试六点：四个W8192 PASS，两个W12288因控制GPU CLI查询超过3s安全取消。事后正常样本不能改写失败。直接NVML V1高点也超时，并暴露退出候选缺client边界；局部修复后，V2预初始化独立进程的最终高点仍combined_query_stale而安全取消。三job按预定规则BLOCKED_MONITOR_PRECONDITION，未执行，不为覆盖计划放松安全门或继续高压重试。新W8192/W10240计时单立组并记录monitor身份，两个宽度12点不能改写原三个宽度18点未完成。旧250ms选择是新组预先固定参数，不是新监控下重新调优。[覆盖及分母](plan-coverage.md)

**最近工作与简单基线。** Nixie已有透明分层迁移，Valve已有selected handles/通道暂停/quarantine并依赖框架恢复语义，MOLT已有在途保护/训练进度/operator snapshot，TGS已有managed超额/提交限流。因此“透明＋Hybrid＋在途保护”不是已建立的新颖性。七项逐章审计继承；Quilt期刊仍403，同题PAGRUS博士论文已覆盖峰值感知准入/共享张量池/compiler事件机制，但不冒充exact journal或任意CUDA安全协议。[机制矩阵](../../nixie-gap-study-20261023/03_related_work_matrix.md)、[Quilt补查](quilt-recheck.md)

B2原HEAD在variadic open ABI构建失败；当前修复版不能冒充原版。MPS control退出33而无server/client；成功Native cuInit也有相同loader消息，不能据此确定根因。managedMemory=1、concurrentManagedAccess=0、pageableMemoryAccess=0，VMM=1不能替代B7需求分页。安全victim-only缺依赖集合、协议与checker，不能删全组guard来补齐。这些不全由5090自动解决，也不是科学NO_GO的证据。[MPS实测](mps-wsl-feasibility.md)、[逐基线状态](plan-coverage.md)

项目服务器checkpoint1已经明确应用：只读继承用户粘贴RTX5090 Native+MPS小探针的kernel区间重叠，与旧封存摘要hash一致，作为历史正观察而非本轮WSL或Nixie+MPS证据。本轮没有建立服务器连接；原始nsys/PID映射及Nixie组合仍缺。[继承收据及用途](server-checkpoint1-inheritance.md)

**候选机制与停止条件。** 只保留“回收独立B时减少无关A停顿”的候选问题，当前不新增调度机制。先完成同到达、全部loss/state正确性、有效后台进展下的Temporal/Hybrid与Native FIFO对照，单列初始化/hold/eval/hash/监控开销。若简单准入、cache协作或公平时间片消除差距，保留负结果。只有真实混合应用可重复的剩余差距、可审查的依赖/暂停集合及端到端改善路径同时成立，才进入一个必要机制的G5；论文主线还需第二种应用/压力支持。

| 假设 | 当前状态 | 最小解除条件 |
|---|---|---|
| H1 共驻为主、突发回收有明显损失 | 实际状态/分层迁移已证，物理容量收益未证；cache控制削弱静态拒绝推论；混合窗口阻塞 | 需先解除窗口/调度准入与高点监控前提；真实状态、baseline available、managed、物理样本分列，与完整FIFO队列比较 |
| H2 字节外停止/排空/恢复在A关键路径重要 | 因子与Host区间支持细分成本；缺已配对无关前台A因果差距 | 请求/进展与Stop、排空、copy/map、恢复按依赖及区间并集对齐；应用首kernel无设备证据保留UNMEASURED |
| H3 MPS+简单准入/保守迁移仍不足 | 未验证；MPS和安全victim-only有不同前提缺口 | 有效MPS server/client与VMM/同步组合，或限定无MPS研究；victim-only仍需安全协议 |
| H4 正确性、公平调参与后台约束下收益稳定 | 八点调参、新V2两宽度Native12/Nixie12完成且未见端到端优势；旧正式高点与固定混合窗口失败保留 | 完整混合对照尚缺。mixed后台seed20/21复用调参，不是完全held-out；仅正式64step容量用独立41..46。更多独立arrival和请求才支持稳定尾部/显著性 |

当前可报告支持范围内真实应用正确性、修复后的可审计迁移/退出、设备采集能力及容量控制。尚不能报告已成立的新系统缺口、稳定性能提升、物理整卡超额或跨进程SM同时执行。G4判断不由任务数量决定。

最终A/B host阶段审计覆盖43个attempt，33个正式合格点由capacity21和Native mixed12组成；拒绝、失败与probe保留但不参与性能。53条取消记录中旧043343的36条不符合新严格审计，另17条位于4个run获精确接受；新的dead-candidate guard没有GPU实际触发，不用整体运行PASS冒充该分支覆盖。详见[最终阶段与终止审计](final-phase-terminal-audit.md)。
