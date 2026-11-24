# 本轮容量与混合实验：最终分组及描述性结果

最终分组依据固定 design/summary/completion，源结果、所选独立报告和 active-window 文件均按 SHA256 核对。原失败、显式修正版本、拒绝、未执行计划点全部保留；图只使用完整通过 phase 的同监控/版本/工作量点。

[显式设计](../analysis/final-capacity-v1/design.json) · [完整聚合](../analysis/final-capacity-v1/aggregate.json) · [各组分母](../analysis/final-capacity-v1/cohort-denominators.json) · [证据目录索引](../evidence_index.csv)

最终图：[容量 PNG](../analysis/final-capacity-v1/figures-layout-v4/CAPACITY_V2_SUPPORTED/capacity-v2-completion.png) / [PDF](../analysis/final-capacity-v1/figures-layout-v4/CAPACITY_V2_SUPPORTED/capacity-v2-completion.pdf)；[24请求均匀](../analysis/final-capacity-v1/figures-layout-v4/MIXED_REQUEST24_V1/mixed-v2-uniform.png)、[24请求突发](../analysis/final-capacity-v1/figures-layout-v4/MIXED_REQUEST24_V1/mixed-v2-burst.png)、[48请求阻塞分母](../analysis/final-capacity-v1/figures-layout-v4/MIXED_WINDOW48_V1/mixed-window48-blocked.png)。各目录同时保留PDF、数据及manifest。[图形QA](final-capacity-figure-qa-v4.json)确认三组figure-data逐字节不变；初版布局也保留。

## 支持范围内两训练任务的完成时间

PERSISTENT_NVML_V2；W8192/W10240，两个实际 MNIST 宽 MLP，各64步、batch128，独立seed对41/42、43/44、45/46。每个数为从同到达到全部训练、评估和hash完成的秒数，包含初始化、排队及显式hold；三个点仅作描述性统计，不作显著性判断。

| Width | 策略 | 合格/计划 | 三个完整时间（秒） | 中位数（秒） | 其它结果 |
|---|---|---|---|---|---|
| 10240 | Nixie Hybrid | 3/3 | 35.193, 26.472, 35.188 | 35.188 | 3/3 plotted |
| 10240 | Native FIFO | 3/3 | 16.992, 17.076, 19.963 | 17.076 | 3/3 plotted |
| 10240 | Native concurrent | 0/3 | — | — | 0/3 plotted, 3 refused |
| 10240 | Nixie Temporal | 3/3 | 27.360, 27.597, 29.008 | 27.597 | 3/3 plotted |
| 8192 | Nixie Hybrid | 3/3 | 15.307, 15.413, 15.913 | 15.413 | 3/3 plotted |
| 8192 | Native FIFO | 3/3 | 14.072, 13.503, 12.984 | 13.503 | 3/3 plotted |
| 8192 | Native concurrent | 3/3 | 12.458, 12.875, 12.551 | 12.551 | 3/3 plotted |
| 8192 | Nixie Temporal | 3/3 | 15.893, 16.120, 16.036 | 16.036 | 3/3 plotted |

Native 静态并发拒绝依据独占峰值之和，属于 NOT_RUN_SAFETY，未强制 OOM。Native operational C=实际空闲−1GiB，Nixie managed预算4096MiB只管VMM大块，另有非managed占用；两者不是相同物理hard cap。cache-aware Native三次加强控制也能保留完整状态并串行完成，因此不能由“拒绝对PASS”推出物理容量优势。

W12288独立035903可行性门曾全数值/迁移验证通过，双真实状态约4.79GiB，159.333s包含慢评估/hash尾部；但正式高点监控安全前提失败，W12288不画性能点、不插值。三job7.187GiB状态点从未GPU执行，BLOCKED_MONITOR_PRECONDITION，不能称整卡物理超额已证明。

## 混合应用与停止条件

旧24-request Native12与新监控24-request Native12各自完整保留。新V2 Nixie的首个24-request试验source和数值/后端验证通过，但前台与两份完整训练状态无共同窗口，独立INCONCLUSIVE；该phase在1/12停止，剩余11未执行，整phase不进入性能排名。

预声明MIXED_WINDOW48_V1固定48请求，uniform1000ms或burst4000ms，32训练步及90/180s期限不变。pilot的Native参考与Hybrid均source PASS，但Hybrid仍无有效共同窗口，phase FAIL。由pilot design的all_prospective_phase_orders保留随后Native12+Nixie12共24点为BLOCKED_WINDOW_PRECONDITION、attempted0。图展示阻塞表，不生成虚构曲线。

同优先级两例已独立执行，phase `20261024-054642-507889-mixed-priority-diagnostic` 为2/2 attempted、FAIL。Hybrid `054643-288046` 的source/独立/backend/window全部PASS，两份完整训练状态共同存续10.617872886s，与9个前台请求服务区间相交；这是CPU观测的逻辑状态/服务窗口，不证明SM同时执行。Temporal `054759-914332` 因主机可用内存1,563,041,792B低于1,610,612,736B安全线而取消，当时GPUfree2,050,936,832B；source/独立FAIL，退出码llm=-15、train0=1、train1=1，backend顺序PASS不改变未完成应用结果。两例均为probe、性能合格点0，不替换原实验、解封24正式点或作策略优劣排名。优先级改变可以解除一个观察窗口阻塞，但当前主机资源仍限制完整对照。

混合后台seed20/21复用调参，属于固定数据/trace的fresh-process重复，并非完全held-out或盲测。每run的24/48请求p95独立展示；不合并成稳定尾部、P99或显著性论断。Foreground-only没有训练任务，只是延迟参考，不是同工作量加速基线。

## 全部分组分母

| Cohort | 状态 | 计划/尝试/未执行 | Source状态 | 所选独立报告 | 性能合格点 |
|---|---|---|---|---|---|
| legacy-native36 | PASS | 36/36/0 | {"NOT_RUN_SAFETY": 6, "PASS": 30} | {"NOT_RUN_SAFETY": 6, "PASS": 30} | 30 |
| legacy-tuning8 | PASS | 8/8/0 | {"PASS": 8} | {"PASS": 8} | 8 |
| legacy-formal18-partial | FAIL | 18/6/12 | {"FAIL": 2, "PASS": 4} | {"FAIL": 2, "PASS": 4} | 0 |
| legacy-native-mixed12 | PASS | 12/12/0 | {"PASS": 12} | {"PASS": 12} | 12 |
| cache-control-20261024-034853-113918-native-cache-aware-series-summary | PASS | 3/3/0 | {"PASS": 3} | {"PASS": 3} | 3 |
| monitor-20261024-043343-324424-pilot | FAIL | 1/1/0 | {"FAIL": 1} | {"FAIL": 1} | 0 |
| monitor-20261024-050624-230738-pilot | FAIL | 1/1/0 | {"FAIL": 1} | {"FAIL": 1} | 0 |
| monitor-20261024-051019-754654-native | PASS | 12/12/0 | {"NOT_RUN_SAFETY": 3, "PASS": 9} | {"NOT_RUN_SAFETY": 3, "PASS": 9} | 9 |
| monitor-20261024-051423-822859-nixie | PASS | 12/12/0 | {"PASS": 12} | {"PASS": 12} | 12 |
| monitor-20261024-052113-863583-mixed-native | PASS | 12/12/0 | {"PASS": 12} | {"PASS": 12} | 12 |
| monitor-20261024-052829-039543-mixed-nixie | FAIL | 12/1/11 | {"PASS": 1} | {"INCONCLUSIVE": 1} | 0 |
| monitor-20261024-053557-290467-window48-mixed-window-pilot | FAIL | 2/2/0 | {"PASS": 2} | {"INCONCLUSIVE": 1, "PASS": 1} | 0 |
| monitor-20261024-054642-507889-mixed-priority-diagnostic | FAIL | 2/2/0 | {"FAIL": 1, "PASS": 1} | {"FAIL": 1, "PASS": 1} | 0 |
| persistent-v2-MIXED_WINDOW48_V1-mixed-native-not-started | BLOCKED_WINDOW_PRECONDITION | 12/0/12 | {} | {} | 0 |
| persistent-v2-MIXED_WINDOW48_V1-mixed-nixie-not-started | BLOCKED_WINDOW_PRECONDITION | 12/0/12 | {} | {} | 0 |
| three-job-not-executed | BLOCKED_MONITOR_PRECONDITION | 3/0/3 | {} | {} | 0 |

此表“性能合格点”只表示组内可作描述性汇总，不代表所有组能互比；旧监控、调参、cache控制与新正式性能完全分组。额外归因、关口和profiling仍在目录索引，未分配为正式性能trial的run另列在cohort-denominators.json，绝不从失败分母删除。

服务器checkpoint1只读历史证据已按旧封存摘要hash继承并应用：[继承说明](server-checkpoint1-inheritance.md)。它是用户粘贴RTX5090 Native+MPS trace，不能冒充本轮服务器连接、WSL或Nixie+MPS验证。

本轮支持受限真实应用正确性、修复后的可审计迁移与退出、若干安全容量控制。G4仍INCONCLUSIVE，G5不进入；物理容量优势、稳定混合SLO改善与跨进程SM同时执行均未得到充分证明。
