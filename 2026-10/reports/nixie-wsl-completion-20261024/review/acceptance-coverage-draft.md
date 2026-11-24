# 本轮验收与历史证据继承映射

2026-10-24，GPU实验已经结束。DONE只表示明确范围内有证据；FAIL、BLOCKED与未执行计划分别保留。最终研究判断仍为INCONCLUSIVE，G5不进入。不能把“除5090外尽量完成”写成所有项目已验证成功。

| 验收项 | 本轮最终状态与证据 | 限制 |
|---|---|---|
| 历史报告及身份 | DONE：旧gap-study、cuBLAS包只读继承；本轮inventory/provenance及逐run hash | 旧版本、调参、正式、probe、profiling分别统计；旧seal复核由最终封存收据记录 |
| 服务器checkpoint1 | DONE：[继承收据与用途](server-checkpoint1-inheritance.md)；旧摘要SHA与上一阶段origins一致 | 用户粘贴RTX5090 Native+MPS trace；未建立新连接、未验证Nixie+MPS，原始nsys/PID映射仍缺 |
| 环境、源码和恢复 | DONE：所有GPU已停止、普通daemon恢复；最终状态见根final-state.json与源码manifest | current指针不能替代逐run固化身份；封存时再次核对 |
| 退出同步异常 | DONE：实际捕获CUDA枚举阶段码4、局部修复、5轮真实应用回归PASS | 原两轮缺原始具体阶段码，不追溯填入；死亡取消不是同步成功 |
| 退出迁移与ready顺序 | DONE：CPU反例、独立审查、真实submitted/unsubmitted死亡取消、035903及正式组 | zero-copy/no-ready不计DMA成功；cuBLAS真错误不获泛化豁免 |
| HostMem/Storage | DONE：计额/借还、部分IO失败metadata、ready生命周期修复及实测 | 不声称任意IO失败均有完整事务恢复或全部退出竞态已证明不存在 |
| 旧49.67%归因 | DONE：固定旧版本两批各30轮继承 | 无迁移已有近50%；不能全部归sleep或设备空间并发 |
| 真实应用正确性 | DONE：6 typed cuBLAS入口、Pythia14M/MNIST/checkpoint、小应用及宽MLP完整loss/状态真值 | 单host线程、primary context、eager FP32；不外推任意CUDA/cuDNN/Graph |
| B0/B1容量与准入 | DONE：旧Native36行30PASS/6拒绝；新V2 Native12行9PASS/3拒绝 | 拒绝为NOT_RUN_SAFETY，不是实际OOM；FIFO与cache加强控制单列 |
| Cache-aware Native | DONE：3 fresh-process配对均PASS，释放886MiB inactive cache，状态/梯度hash及24 storage身份不变 | 真实状态3.368GiB共存，应用协作且串行compute，不混入64step正式时间 |
| B3/B6公平调参 | DONE：8候选各一次，两策略均选250ms | 第5轮旧FAIL与显式v2并存；新监控固定250ms，不称重新调优或最优 |
| B3/B6正式容量 | DONE：V2 W8192/W10240 Nixie12/12 PASS，与新Native同版本/监控比较 | 没有显示Nixie相对FIFO的完成时间优势；旧18点仍4PASS+2FAIL+12未执行 |
| W12288大状态 | DONE：035903两job32step可行性门全数值与迁移PASS，约4.79GiB真实状态 | 159.333s含长评估/hash尾部；正式高点监控BLOCKED，不能当容量收益/整卡超额 |
| 三job | BLOCKED_MONITOR_PRECONDITION：CPU_READY、GPU执行0 | 7.187GiB实际状态设计未测；未放宽GPU1GiB、RAM1.5GiB、3s新鲜度或deadline |
| 混合24请求 | 新Native12PASS；Nixie source PASS但独立INCONCLUSIVE，phase FAIL 1/12 | 三状态观察窗口缺失，剩余11未执行；partial source PASS不进入该phase性能 |
| 混合48请求 | 固定pilot phase FAIL 2/2；预定Native12+Nixie12共24点BLOCKED_WINDOW_PRECONDITION、0执行 | 没有反复延长到PASS；48图只显示阻塞分母，不伪造曲线 |
| 同优先级诊断 | DONE：两例phase FAIL；Hybrid全验证PASS、10.617872886s状态交集/9请求，Temporal因RAM安全线取消 | 两例都是probe、性能点0；不解封原24点、不比较速度、不作为新机制 |
| 设备活动 | DONE：CUPTI13.3正式15轮五配置、50worker数值独立复核 | kernel存续区间可交；短进度样本交集0，独立时钟误差界不足，SM同时执行UNKNOWN |
| B2原版 | BLOCKED_COMPATIBILITY：原HEAD独立build在variadic open ABI失败 | 原checkout未改；当前修复版不是原版论文baseline |
| B4/B5 MPS组合 | BLOCKED_CURRENT_STACK：隔离control退出33、无有效server/client | Native FIFO不能改名成完整B4，未测MPS+VMM迁移；不泛化全部WSL |
| B5直接victim-only | BLOCKED_PROTOCOL：缺共享handle/IPC/peer/回调依赖集合、选择性暂停状态机及checker | 不能删全组guard冒充实现；这是未完成强基线，不偷换为G5，也不只缺5090 |
| B7 TGS/UVM | BLOCKED_PLATFORM/ARTIFACT_REQUIREMENTS | managedMemory=1而concurrentManaged=0/pageable=0；VMM不证明需求分页，未安装系统依赖或冒用作者系统 |
| 相关工作 | DONE：7项继承及同题PAGRUS博士论文机制补查；Quilt exact journal BLOCKED_SOURCE | 403证据保留；博士论文不冒充确认的同版期刊全文 |
| 最终汇总/图/分母 | DONE：[容量characterization](final-capacity-characterization.md)、16组design/aggregate、128容量/混合/cache run、263目录索引、英文PNG/PDF | 目录数不等于独立试验数；完整phase门及source/report/hash核对；旧/新monitor、worker、build与arrival不混池 |
| G4/G5 | INCONCLUSIVE / G4-gated | 有修复与可行性，但未建立强基线之上的稳定剩余差距、物理容量优势或SM共驻 |

## 产物与继承映射

旧计划要求的00_inventory、01_execution_audit、02_attribution、03_related_work_matrix、04_workload_support、05_characterization、06_go_no_go、one_page_gap在旧gap-study包保留，描述旧轮次。本轮用inventory/env及逐run metadata更新环境；review/01_execution_audit.md记录执行；旧02/03只读继承加本轮MPS、Quilt、cuBLAS审计；review/final-capacity-characterization.md与analysis/final-capacity-v1提供新的05；review/research-decision.md提供新的06及G4判断。根README提供总入口，不能仅复制旧同名报告声称本轮全部完成。

全部成功、失败、拒绝、取消、超时与未执行点由analysis/final-capacity-v1/design.json、aggregate.json、cohort-denominators.json精确分组，evidence_index.csv/json提供目录/版本索引。聚合CPU反例45项PASS；图形布局修订后12项绘图检查PASS，最终全CPU由final-cpu-validation.json记录。四张最终PNG已目视检查，同时导出PDF；三组figure-data在布局改前后逐字节一致，见final-capacity-figure-qa-v4.json。原布局保留，新推荐图在figures-layout-v4。

混合后台seed20/21复用调参，不称held-out/盲测；64step正式容量用41..46独立seed。每run24/48请求p95不池化成稳定尾部，不报告P99、显著性或泛化SLO。A/B关键路径分析只作host区间描述与依赖归因，不能将Stop/copy envelope全部算GPU停顿。

Root负责最终README、环境/源码/二进制确认、统一逐文件manifest、seal ZIP及旧seal复核。canonical根scripts普通文件的历史复制失误保留原件及hash；实际执行脚本始终在Windows镜像，正确快照在scripts-snapshot。最终同步必须显式映射该普通文件，不得覆盖Windows脚本目录。详见canonical-scripts-path-collision.json。
