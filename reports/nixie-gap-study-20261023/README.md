# Nixie 研究缺口验证：WSL 阶段 checkpoint2

更新：2026-10-24，Asia/Shanghai。指导文件为 [执行书副本](configs/guidance-plan.md)。已结合项目聊天“服务器checkpoint1”，并保留服务器证据与 WSL 实测的来源差异。

本轮新增两批各 30 轮归因实验，均通过；另完成 13 轮真实应用 pilot（1 校准、9 性能、3 checkpoint 正确性），均通过。未修改 v3 Runtime 源码或二进制。当前研究判断为 **INCONCLUSIVE**：可运行性与状态正确性已有实测，真实容量压力下的强基线差距仍缺证据，暂不进入 G5。

## 本轮最重要的结论

1. 清洁复核中，288 MiB managed 预算下，有 5 ms 人为停留时 Hybrid 相比同协议 Temporal 缩短 48.47%，去掉停留后为 18.06%。512 MiB 无迁移条件下，有停留仍缩短 49.91%。旧约一半提速高度依赖实验条件，不能独立归因于减少迁移或 GPU 并发。
2. 服务器 checkpoint1 的用户粘贴 Nsight trace 含两类 kernel 各六条，活动区间重叠约 82.448 ms。仅支持服务器 Native+MPS 小探针的观察；原始报告、源码和 Nixie+MPS 组合仍未取得或验证。
3. Native Pythia-14m + MNIST MLP 在三个独立种子下全部成功。生成 token、训练最终参数及 Adam 状态与对应独占运行完全一致；独立 checkpoint 恢复 cohort 也与连续训练完全一致。测试准确率最低 97.67%。
4. 真实应用 pilot 最低采样空闲显存 5517 MiB。LLM 峰值 reserved 92 MiB，训练 72 MiB（恢复检查 74 MiB）。这是小规模可行性实验，没有物理容量压力；cuBLAS 路径在 Nixie 下仍未通过覆盖审计。

## 阅读顺序

- [00 环境与原始证据](00_inventory.md)
- [01 执行机制与服务器衔接](01_execution_audit.md)
- [02 归因结果](02_attribution.md)
- [03 相关工作矩阵](03_related_work_matrix.md)
- [04 真实应用与支持边界](04_workload_support.md)
- [05 当前特征与强基线缺项](05_characterization.md)
- [06 推进判断](06_go_no_go.md)、[一页研究差异](one_page_gap.md)
- [服务器 checkpoint1 证据说明](server-checkpoint1/README.md)

主要数据：`analysis/clean/attribution_runs.csv`、`analysis/real_app_runs.csv`、`analysis/real_app_requests.csv`、`analysis/reclaim_timeline_intervals.csv`。图均由保存数据生成；未运行的压力曲线和候选对比图显式标为 NOT RUN。

原始运行位于 `runs/`、`real-app-runs/`。实际版本、diff 和哈希位于 `environment.json`、`source-final/`；命令、退出码、校验与资源样本保存在各 run 目录。Windows 下载成功的公开模型和数据及其 SHA256/官方校验记录保留在 `apps/`，原 WSL DNS 失败记录也保留。

结束状态：一个普通 daemon，`--shmem 128m --hostmem 256m --device-limit g:0.5 --auto-prefetch false`；实验开关关闭，0 个已注册客户端，SHM 健康。见 [最终检查](final-state/state.json)。历史 PID 仅供证据追踪，不得当作未来清理依据。

Canonical WSL 路径：`/home/biubiu/nixie-experiments/gap-study-20261023`。当前目录是 Windows 可阅读交付副本。旧 Research A/B/C 封存包保持原样；当前新包的哈希和逐文件清单位于同级 checkpoint2 seal 记录。
