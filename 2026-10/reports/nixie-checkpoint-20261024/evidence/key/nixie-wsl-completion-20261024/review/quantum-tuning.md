# 受控时间片基线参数

本轮只扩展已有研究 scheduler 的冷却时间参数，用于 G1/G3 公平 Temporal/Hybrid 对照；不新增调度策略或 G5 机制。

- `NIXIE_RESEARCH_QUANTUM_MS` 仅接受字符串 `10`、`50`、`100`、`250`；未设置为原 250ms。
- 未启用有效 `NIXIE_RESEARCH_SCHEDULER` 时完全忽略此变量，不改变普通 daemon 的动态策略/优先级时间。
- 启用时非法输入明确失败，不能悄悄回落至 250ms后让实验误贴10ms标签。
- `ScheduleQueue::new` 冻结同一 Duration；普通 `schedule_out` 和 Hybrid `hybrid_enable` 都调用 `research_cooldown`。`research_policy_selection.quantum_ms` 由同一 Duration产生。
- 运行 manifest 保存实际环境；必须确认daemon trace的quantum_ms与声明一致，不依赖命令行变量本身作生效证据。
- 默认250、短时间片的调参/测试轨迹分开；先冻结选择规则，再评估双方，不只优化Hybrid。

修改文件：`src/daemon/src/runtime/schedule/research.rs`、`policy.rs`、`scheduler.rs`。scheduler仅替换hybrid_enable内硬编码250ms的call site；退出竞态修复是另一个独立改动。

新增 Rust CPU 单测3项：默认/白名单；非法输入；所有策略共享配置且研究关闭时不改变普通冷却时间。源码审计阶段没有运行cargo或GPU；由主任务统一构建和运行，最终以新build/test日志为准。
