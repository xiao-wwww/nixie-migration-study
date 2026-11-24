# 首次 Hybrid GPU 实验独立复核

复核对象：`runs/20261023-085939-917820-hybrid-cap288-smoke`。本次复核只读取保存的原始 daemon/task 日志、采样、metadata 与结果；没有重跑 GPU、修改源码或修改 harness。使用独立的标准库内存分析重新配对和计数，没有以 `hybrid-validation.json` 的 PASS 作为正确性依据。

结论：本轮原始记录与既有 PASS 一致，未发现遗漏的迁移失败、预算越界或缺少 Stop 确认。结论限定为已实现的 opt-in、单 GPU、allocation/ATen elementwise 路径；不是默认 Nixie 自然压力迁移或跨进程设备内核同时执行的证明。

## 数据完整性与固定工作量

每任务 96 MiB FP32，共 6 个 16 MiB buffer。三项任务均逐项记录第 1–250 次迭代，退出码均为 0。最终日志完整列出全部 6 个 buffer 的 min/max（预览未截断），每任务检查 25,165,824 个元素，共 75,497,472 个元素。

根据初值 `task×32+buffer_index` 和 250 次加一，独立重算期望值与 checksum：

| Task | PID | 最终各 buffer 值 | 独立期望 checksum | 日志 checksum |
|---|---:|---|---:|---:|
| 1 | 306337 | 282–287 | 7,159,676,928 | 7,159,676,928 |
| 2 | 306330 | 314–319 | 7,964,983,296 | 7,964,983,296 |
| 3 | 306334 | 346–351 | 8,770,289,664 | 8,770,289,664 |

每个 buffer 的实际 min、max、expected 都等于上述推导值。当前 workload 文件 SHA256 与本轮 metadata 记录一致。

## 复制与暂停证明

将每个复制按 PID、allocation ID、device、source、destination 逐次配对，得到 82 个 start 和 82 个成功 end；没有悬空 start、失败 end 或取消事件。每次实际 bytes 等于 planned bytes，记录 duration 精确等于 end−start，且 error 为 null。

| 方向 | 实际复制字节 | MiB |
|---|---:|---:|
| GPU→SHM | 788,529,152 | 752 |
| SHM→GPU | 788,529,152 | 752 |

额外检查了每个复制的**整个 start→end 区间**：最近原子 active-set 为空，且区间内没有任何非空 active-set。此检查比只核验 migration_start 时为空更严格，本轮没有不匹配。

31 个全组 Stop 事务均有对应结束记录，结束 epoch 等于开始 epoch+1，target 和 acknowledged 集合一致且无重复。全组 Stop 涉及 92 个独立 PID/sequence 确认；每个确认均在本次 Stop 的时间窗内匹配 sidecar quiesce_begin/end，end 的 in-flight=0 且 sync_success=true，未重用旧 sequence。本轮没有使用 OS-dead 例外。

任务日志合计有 154 对完整 sidecar quiescence 记录，全部同步成功。92 对用于全组 Stop，其余对应个体暂停与 Enable 前的能力/同步探测。既有 validator 的 116 次 sidecar ack 计数包含全组 Stop 与个体暂停，不含 38 次 Enable 前探测，与原始日志相容。

每条 hybrid_evict_quiesced 的源 PID 都属于同 epoch 已完成的 Stop 集合。既有 validator 另检查 Enable 同代 admission、成员守恒、未结束 Stop 和显式失败事件；本轮也没有 hybrid_failure 或 hybrid_stop_failed。

## 预算与资源

38 条 coherent admission 都具有完整 inventory，且 `managed_resident_bytes + pending_bytes + restore_bytes ≤ 301,989,888`。所有 restore_bytes 均为 0；最大投影正好为 288 MiB，没有超额。最多同时授予 2 个进程提交许可；go 到最后 complete 的窗口内，2-PID 许可区间累计约 2.494 秒。这是 CPU 许可状态证据。

逻辑 WSS 总量为 288 MiB，不能据此假定 managed handle 也是 288 MiB。运行中的逐进程快照显示每个进程 total managed 为 130 MiB，与 PyTorch reserved 相容；三个 total 的相加属于非原子观察，不能用于证明某时刻 resident 准入。预算正确性仍以串行准入事件为准。

13 次资源采样中，物理 GPU 最低空闲为 5,162 MiB，WSL MemAvailable 最低约 4,513.4 MiB；没有接近物理显存安全下限。daemon 原始 trace 中 WARN=0、ERROR=0。最终进程注册列表为空。

## 尚未覆盖的证明边界

1. 本轮所有 quiesce_begin 的 in-flight 都为 0。它证明同步确认与空 active-set 条件得以保持，但没有在这次 GPU 实测中触发“Disable 遇到非零 host submission lease 后等待排空”的路径；该路径目前依赖源码协议和 CPU 单元测试，不能描述为本轮 GPU 已覆盖。
2. 此次仅验证 GPU↔SHM，没有本轮 SHM↔HostMem 操作。前阶段的四方向证据属于另一 cohort。
3. 2 个进程同时获准提交，不等于设备 kernel 区间重叠。跨进程 profiler 的校准误差尚无独立上界，设备并发状态应保持 UNMEASURED。
4. cuBLAS/torch.mm、CUDA graph/capture、async allocator、第三方或直接 driver launch API 不在本轮 Hybrid 覆盖范围。已验证的 elementwise 路径不应扩展成这些 API 的安全保证。
5. 单次 smoke 只能支持功能与安全记录复核，不能支持性能收益、稳态公平性或尾延迟改善结论；需要随后相同协议、相同时间片的 temporal 上限 1 对照与重复实验。

本轮可进入重复 pilot 与预先定义的性能对照；以上边界应保留在后续报告中。

## 后续 V1 pilot 失败记录

随后保存的 `runs/20261023-090038-403178-hybrid-cap288-r3` 为 FAIL，不能因本 smoke 通过而合并成“全部 pilot 通过”。该轮任务退出码为 `[0,1,1]`，只有 Task 1 完整完成。原始 trace 明确记录 migration 超过 30 秒 deadline、取消并排空 workers，以及 `hybrid_failure`；既有 validator 正确保留该失败，没有只凭 144 个成功 buffer-copy end 把整轮误判为 PASS。

主任务正在修正通道关闭状态的竞态，并将用新二进制重新执行 v2 gates/pilot/对照。修复后的运行应依据二进制 SHA256 与 cohort 区分，旧 PASS 和此旧 FAIL 都须保留，不能混入 v2 性能统计。本报告首次 smoke 的逐项复核仍成立，代表范围不因此扩大。

额外查看已通过的 V1 `20261023-090013-135291-hybrid-cap288-r1`，发现一个真实非零提交排空样本：PID 308756、sequence 49，begin 的 monotonic_ns=221136845786939、in-flight=1；end 为 221136846045924、in-flight=0、sync_success=true，相隔 258,985 ns。它补充了一次实际负载下从非零变零的记录，不改变首次 smoke 自身全为零的事实，也不能将单个覆盖样本扩展成所有竞争时序均已证明。该功能证据保留于 V1，不并入后续 v2 性能统计。
