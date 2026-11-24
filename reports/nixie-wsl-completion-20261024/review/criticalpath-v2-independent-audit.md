# Host 关键路径输出独立复核

使用退出修复代理冻结的 v2 parser，只读分析四个已结束 run；输出在 `analysis/criticalpath-v2/`，不覆盖旧 parser 输出或原 run。逐文件 SHA256、原 source status、独占时间分区总长/连续性/边界、成功迁移字节与原 daemon end 的对照均通过，见 `criticalpath-v2-independent-audit.json`。

| Run | 原结果 | Stop cycles / steady training | 不完整 copy attempts | 解释 |
|---|---|---:|---:|---|
| 032531 W12288 HostMem gate | FAIL | 37 / 1 | 6 | 保留 runtime failure；88.7 s 的停止到进展观察并集含失败后的右删失等待，不能当作正常恢复延迟 |
| 034034 W10240 backend-ready gate | FAIL | 51 / 13 | 1 | 保留已知 D2H 退出失败及右删失；新代码不追认该轮 |
| 035700 W10240 terminal-runtime pilot | PASS | 52 / 10 | 0 | 独立应用/后端 gate 同时 PASS；steady control 并集2.37061 s、停止到后续进展观察并集2.42489 s，仅为host观察量 |
| 035903 W12288 terminal-D2H gate | PASS | 63 / 17 | 0 | 初始化36、评估/退出10 cycles；steady control并集49.41221 s，停止到进展观察并集50.09092 s，不能替代同条件收益比较 |
| 033458 Native admission mixed | PASS | 0 / 0 | 0 | 24/24请求完成，零daemon迁移/Stop；这不是证明 Native 与 Nixie 请求暴露已被配对比较 |

所有分析均保持 DESCRIPTIVE_ONLY。初始化、首步状态分配/hold及评估/退出不进入主 steady-training 口径；一个 optimizer step 可能对应多次 intervening Stop，不能把全部恢复时间分配给单一 Stop。独占 label partitions 可相加，普通操作包络不可直接相加。复制 RPC 包络含等待，context-sync bracket 含观测开销，均不是 CUPTI device duration。

v2 将未提交的 OS-dead 取消保留为 zero-width no-copy 观察，ProcessExited 容量字节另计，不进入成功复制或 copy envelope。上述四轮没有新 terminal 取消，实际新分支仍需新原始证据。本结果不证明无关前台 A 的因果停顿，也不改变 G4 INCONCLUSIVE/G5不进入。

新增035903后的独立验算见 `criticalpath-v2-independent-audit-with-035903.json`，五轮全部通过；新高点仍没有触发 terminal 取消。`backend-coverage-035903.json` 同时保留实际HostMem/Storage双向流量、同allocation identity覆盖和应用相位界限。训练结束后 train0 的71.657 s、train1的103.287 s属于评估+完整状态哈希+输出尾部；冻结worker没有eval_end/hash_start事件，故两者内部拆分UNMEASURED。该尾部包含在应用端到端指标，但不能计为训练步恢复。
