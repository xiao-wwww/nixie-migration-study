# G2：真实应用支持与正确性

状态：**NATIVE_PILOT_PASS；NIXIE_REAL_APP_GATE_UNMET**。

使用公开预训练 [EleutherAI/pythia-14m](https://huggingface.co/EleutherAI/pythia-14m)，实际冻结 revision `cf967c0a9a04383db6f7b1108d86b2962634b4ac`、Apache-2.0、safetensors 权重；模型文件 SHA256 对照 Hub LFS，未启用 remote code。MNIST 来自 torchvision v0.24.0 的公开 mirror，四个文件 MD5 对照其源码并另存 SHA256。见 `apps/model-manifest.json`、`apps/data-manifest.json`、`apps/setup/windows-public-assets.json`。

前台：GPTNeoX eager、FP32、greedy、每请求固定生成 16 token；外部控制器按冻结 seed 产生平均 4 请求/s 的指数到达，记录 scheduled 与实际 arrival 时间。延迟从实际 arrival 计时，排队计入 TTFT/E2E。后台：MNIST MLP 784–256–128–10，Adam 0.001，batch128，4096 步，固定数据顺序与确定性计算，记录每一步有效进展。

13 轮全部 PASS、16 个应用进程全部退出 0。分组为 1 次独立校准、三个 seed 各 LLM solo / train solo / Native pair 共 9 次性能 pilot、三个单独 train-resume 正确性运行。checkpoint 运行不混入性能对比。

三 seed（20/21/22）均满足：

- 独占与 pair 的每一请求、每一生成 token 完全一致。
- 连续独占、pair、半程保存并重新建立 model/Adam 后恢复三者，最终所有参数与 optimizer 状态逐项哈希一致。
- 每轮训练 4096 个有效 optimizer step；测试准确率最低 97.67%。没有把重跑或失败步骤算作额外有效进度。

checkpoint 测试验证的是 **应用级显式保存/恢复、同进程重新建对象**，没有声称 Runtime 自动迁移成功或跨进程故障恢复。完整结果见 [三 seed 校验](real-app-validation.json)。

| 路径 | Native | Nixie Hybrid |
|---|---|---|
| 冻结 ATen pointwise 微基准 | 已有基线 | 本轮 60 轮协议覆盖内通过 |
| Pythia-14m 自回归推理 | 本轮通过 | NOT_RUN，cuBLAS/driver 提交覆盖未证实 |
| MNIST MLP + Adam | 本轮通过 | NOT_RUN，同上 |
| checkpoint 恢复 | 本轮应用级通过 | 未验证 |
| Graph / async allocator / 多 host 提交线程 | 本 pilot 未用 | 保持既有限制，不扩展通用支持主张 |

显存：LLM peak reserved 92 MiB，训练 72 MiB，checkpoint 恢复 74 MiB；不是全进程实际驻留量。全设备采样空闲最低 5517 MiB，包含其他显示/驱动开销，不能从 reserved 推导“容量利用率”。

请求样本每个评估模式仅 72（3×24）；不报告稳定 P99。校准 seed17 的 12 请求在评估前冻结 2×/4×P95 实验阈值 437.71066/875.42132 ms；它们不是业务 SLA。Native pair 达标 67/72 和 72/72，失败/超时/拒绝为 0，全部到达均在分母内。见 [逐请求 CSV](analysis/real_app_requests.csv)。
