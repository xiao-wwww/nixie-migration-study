# G3：已测特征与未完成的强对照

状态：**PARTIAL_NATIVE_CHARACTERIZATION；PHYSICAL_PRESSURE_NOT_RUN**。

| seed | solo P95 TTFT ms | pair P95 TTFT ms | pair/solo 训练吞吐 |
|---:|---:|---:|---:|
| 20 | 130.97 | 126.10 | 1.143 |
| 21 | 221.45 | 643.92 | 0.697 |
| 22 | 65.97 | 73.40 | 0.865 |

延迟/吞吐变化不稳定，没有单调优势。三次不同轨迹、资源调度与短运行窗口都可能影响结果；seed20 的吞吐上升不能被解释为共享必然加速。训练吞吐是整个固定工作量窗口，包含前台结束后的训练；不能冒充持续共运行期间的稳态吞吐。CPU 观察到前台服务与训练窗口相交，但未采集设备活动，不能推导 kernel 同时执行。

![Native pilot](analysis/real_app_pilot.png)

受控 288 MiB 微基准已产生真实 GPU↔SHM 操作，记录完整；它仍是逻辑 managed 预算，不是整卡物理容量压力。零 sleep 的 [host 时间线](analysis/reclaim_timeline.png) 展示各任务提交门等待及 host 观察到的 migration operation。操作耗时不能单独当成 DMA 时间，map-only、首 kernel 和完整 device drain 时间仍 UNMEASURED。没有把重叠的阶段简单相加。

| 基线/对照 | 本轮状态 | 缺失项 |
|---|---|---|
| B0 独占 Native | MEASURED，小真实应用 pilot | 更代表性的模型/到达/长期稳态 |
| B1 Native 并行 | MEASURED，同一小应用 pair | 同负载 MPS；物理压力 |
| B2 论文固定上游 | NOT_RUN | 推荐 commit 独立构建、兼容性与完整配置 |
| B3 同协议 Temporal | MEASURED，仅合成负载、250 ms | 短时间片调优；真实应用覆盖 |
| B4 MPS + admission | NOT_RUN | WSL 当前工具缺失；服务器仅小探针证据 |
| B5 全组/直接 victim-only 回收 | 全组仅合成路径已测；victim-only NOT_RUN | 安全隔离/同步依赖验证与真实应用 |
| B6 当前 Hybrid | MEASURED，仅受控微基准 | cuBLAS 覆盖与物理压力 |
| B7 UVM/TGS | NOT_RUN | 当前硬件/软件兼容性和同条件配置 |

因此没有绘制伪造的压力前沿或候选收益曲线。`pressure_frontier`、`simple_vs_candidate` 图明确显示 NOT RUN；其 schema 和绘图入口保留。未知 API 被隔离到 Native，不让错误的透明性前提污染迁移实验。

最有区分力的下一项证据：先确保真实应用提交路径受控，再在同一可采集设备活动的平台比较“只停安全 victim”与全组 Stop，测量仍驻留 A 的额外停顿及后台有效进度。当前受控微基准与 Native pilot 尚不能取代这项对照。
