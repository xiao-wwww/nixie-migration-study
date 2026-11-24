# 一页研究差异：当前证据与待验证假设

**真实观察。** WSL 新增 30 轮归因筛查与 30 轮清洁复核均通过。无迁移、有 5 ms 人为停留时仍有约 49.91% 耗时改善；去掉停留后，288 MiB 预算下约 18.06%，不能把旧约一半收益独立归给迁移或 GPU 并发。[归因数据](analysis/clean/attribution_runs.csv)。Native Pythia-14m + MNIST 训练的三种子 pilot 跑通，逐 token 和完整参数/Adam 状态一致，显式 checkpoint 恢复也一致；物理空闲最低 5517 MiB，未构成容量压力。[真实应用](analysis/real_app_summary.json)。服务器 checkpoint1 有 Native+MPS 小探针活动区间重叠，但仅取得用户粘贴 trace，未验证 Nixie 组合。[来源边界](server-checkpoint1/README.md)。

**最近相关工作边界。** Nixie 已讨论 co-location/policy extension；Valve 使用选择性 handles、quarantine 与框架重算；MOLT 已保护在途 slots、保留训练进度并重算 activation；Prism 具备 elastic pool 和预热 engine，TGS 已透明迁移 managed state。因此透明、Hybrid、保状态或在途保护各自都不能作为新贡献。候选差异只剩“缺乏框架重算语义的独立有状态 CUDA 应用，对另一仍驻留应用的回收干扰”，它仍是假设。[章节级矩阵](03_related_work_matrix.md)。

**简单基线剩余缺口。** 当前尚未测出不可被简单基线消除的真实缺口。cuBLAS/driver 入口覆盖、上游 B2、短时间片、MPS+admission、直接只停安全 victim、实际容量曲线与无关 A 的 device 关键路径都未齐备。Native 尾延迟在三个 seed 中变化不一，不能用最差一次或受控逻辑 cap 替代物理压力下的系统性损失。[基线状态](05_characterization.md)。

**拟验证机制与判断。** G4 为 **INCONCLUSIVE**，不启动完整新 Runtime。先解决入口覆盖，复核服务器原件并验证 MPS+Nixie；然后在真实应用同条件对照中测“全组暂停 vs 直接安全 victim-only”，同时约束后台有效进度。若简单方案已消除差距，停止扩展；若跨负载仍有可归因且稳定的损失，才选择一个最小机制并做消融。[推进条件](06_go_no_go.md)。
