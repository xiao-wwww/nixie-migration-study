# WSL 退出阶段：11 轮证据整合

退出问题已定位为控制线程在 CUDA 驱动关闭窗口收到 `CUDA_ERROR_DEINITIALIZED (4)`。新诊断捕获的失败均位于 `cuDeviceGetCount`，未进入 context 同步。修复后五轮正式回归全部通过数值比较、调度协议及模型/Adam 状态覆盖核验；其中三轮严格调用检查直接通过，两轮实际触发码 4，由明确的 OS-death 取消协议核验通过，失败同步字段始终保留 false。

这五轮覆盖 seed 20/21/22、active limit 1/2 和 checkpoint 恢复。另有修复后首次运行因验证器重复读取 daemon 双日志被记为 FAIL，原结果保持不变；独立单流复核通过。计入这次运行，修复后真实取消路径共观察三次，失败至 OS 确认退出分别为 **11.381、11.315、33.822 ms**。所有失败 PID 在失败后均没有新的已记录 cuBLAS 提交/返回、allocation_map、Enable、迁移启动/完成或 DMA 授权。

| 阶段 | 轮数 | 结果与证据解释 |
|---|---:|---|
| 原封存异常 | 2 | 原调用严格检查 FAIL；旧取证通过。CUDA 数值码/阶段未记录，不能补称为码 4。 |
| 仅增加诊断 | 3 | 前两轮 strict PASS；第三轮实际捕获枚举码 4，strict FAIL 保留。 |
| 修复后首次输入错误 | 1 | 原总结果 FAIL，daemon stdout/trace 同一事件被重复读取；单流独立核验 PASS。 |
| 修复后正式回归 | 5 | 全部 PASS；3 次 strict PASS，2 次 OS-death 终止取消，原 strict FAIL 嵌套保留。 |

![退出时序](exit-timeline.png)

图中的蓝点仅显示应用完成时刻以说明故障窗口，不作为释放资源的证明。灰色失败标记表示历史错误码缺失；红色表示实际记录码 4。绿色标记来自 OS 退出证据。历史/诊断轮使用 Stop 总结中的 OS-dead 时间，修复后使用更早、直接关联失败请求的取消事件，因此这些毫秒数不能当作前后性能对比。

- [逐轮 CSV](exit-cohorts.csv)：原始状态、strict 状态、CUDA 阶段/码、PID/sequence、false 同步、退出延迟、后续权限/DMA检查及对照结果。
- [逐轮 JSON](exit-cohorts.json) 与 [原始关键事件](terminal-events.json)：保留日志行号及时间戳。
- [输入 SHA-256 清单](source-manifest.json)：只读取原证据，没有覆盖完成的运行结果。
- [PDF 时序图](exit-timeline.pdf)：标准 Matplotlib 生成，已核验对应 PNG 视觉输出。
- [源码边界再审](../../review/exit-sync-boundary-review.md)：失败锁存、OS-dead 排除迁移授权、SHM 隔离路径和未覆盖边界。

这里确认的是退出取消得到正确处理，不是驱动已经不会返回关闭错误。DMA 中途 DEINITIALIZED 的隔离分支有源码及 CPU 测试支持，本轮没有真实 GPU 故障注入证据。
