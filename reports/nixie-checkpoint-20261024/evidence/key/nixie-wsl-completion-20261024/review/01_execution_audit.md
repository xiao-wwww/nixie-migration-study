# G1 执行机制审计与当前可行边界

2026-10-24；本文件是指导计划4.1/4.2的交付入口。完整结果、原始路径和三轮统计见 [overlap-results.md](overlap-results.md)，工具修复与时钟限制见 [cupti-userspace-isolation.md](cupti-userspace-isolation.md)。

| 计划步骤 | 本轮状态 | 证据与边界 |
|---|---|---|
| 单进程、单stream持续kernel采集 | PASS / MEASURED | 3轮同stream各16个真实CUPTI记录；顺序负控交集0 |
| 单进程、两stream采集正控 | PASS / VERIFIED_INTERVAL_OVERLAP | 3轮都有活动区间相交及密集进度点；明确不是SM共驻证明 |
| 普通两进程、无MPS | PASS / MEASURED；严格跨进程overlap UNKNOWN | PID/context/stream/correlation、UUID、算术样本完整；记录区间有交集，但独立GPU插值误差界未取得，短进度交集为0 |
| Nixie 1/2 slots，无迁移小探针 | PASS / MEASURED | 两配置各3轮数值正确且真实sidecar绑定；1slot记录区间交集为0，2slots区间可相交，不能据此主张空间计算并发 |
| Native MPS两客户端 | BLOCKED_IN_CURRENT_STACK | 官方隔离control最小启动退出33，未建立server/client，完整日志保留；不是“缺命令”推测 |
| Nixie+MPS无迁移、VMM、同步范围 | BLOCKED / NOT_EXECUTED | 前置MPS server尚未建立，不能声称组合兼容或不兼容 |
| Nixie+MPS受控迁移 | BLOCKED / NOT_EXECUTED | 同上；现有普通Context下迁移验证属于另一分支 |
| RTX5090、原生Linux能力 | DEFERRED_BY_USER | 本轮不连接、操作或推断该机器能力 |

计划要求的 `device_overlap.csv` 位于 `overlap-analysis/final/device_overlap.csv`，逐轮列出明确观察窗口、交集、并集及交集/并集比率。比率使用保存的CUPTI活动区间；跨进程值明确标注未经独立误差界保证的名义值，正交集保持UNKNOWN。0交集标NOT_OBSERVED，绝不与无activity的UNMEASURED混淆。内核活动区间可能含暂停，因此这些比率不是GPU计算利用率。

独立矩阵幂校验50份worker、1,853,412个样本全部通过；`.cu`与`.cubin`身份一致。profiling与先前不带CUPTI的cohort分别保留，插桩耗时不混入性能基线。图 `overlap-analysis/cupti15/device-progress.png/pdf` 展示实际设备采样点，原始CUPTI buffer保留在每个run。

本轮排除了“WSL全面不能采集设备活动”的旧假设，恢复了可复查的采集路径。跨进程空间计算并发没有达到计划4.2的严格验证标准，应停止该主张；共驻留减少迁移、容量收益和排队行为仍可独立评价。MPS前置失败使B1的MPS分支、B4、B5及相关候选机制比较受限，不能将普通Context结果写成击败MPS简单基线。旧49.67%收益拆因素的独立结果仍应由归因报告给出，不能从本微型probe推导。

MPS动态装载消息已做成功Native cuInit对照：同样出现 `cuPvtCompilePtx/cuPvtBinaryFree` 查找消息但cuInit=CUDA_SUCCESS，因此这些消息不是已确认致因。没有提取或替换Linux驱动库来强行启动MPS。当前已确认的是这一具体用户态/WSL组合接入未成功；平台支持与内部ABI不匹配仍未分离。
