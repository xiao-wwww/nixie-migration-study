# V3 Hybrid 最终 cohort 独立复核

结论：`hybrid-v3-atomic-evidence` 的 25 个正常实验保存结果全部通过独立原始日志复核；另 3 个 V3 负例均按预期拒绝。15 个未插桩性能对照中，每种 policy 各 5 次。没有把 V1/V2 的成功或失败混入此 cohort。

复核仅做本地文件读取与标准库内存分析，没有启动 GPU、重跑任务、修改源码或修改 harness。结果不是仅抄录既有 validator 的 PASS：重新计算最终期望值、迭代序列、复制配对、整个复制期间 active-set、Stop token/sidecar 确认、准入预算及 makespan。

## 可追溯性

本 cohort 覆盖 `20261023-141259-472686-flags-off-correctness-regression` 至 `20261023-141802-339501-profile-spatial-fifo`：1 个 flags-off 回归、2 个低压力 spatial、1 个 Hybrid smoke、3 个 Hybrid pilot、15 个性能对照、3 个独立 profiler 任务组，共 25 轮、69 个任务进程。全部任务退出码为 0，并有完整结束校验。

25 轮使用同一二进制和同一 workload 文件：

| 文件 | SHA256 |
|---|---|
| nixie | `ae099ed0e4bf8882e7671745ffd2605912c66a27be8cd947366296068d287474` |
| libnixiesidecar.so | `7a57646f79ab65fba8c7996fa46d9b2c33c5c43a80139ef697bc3b5daf51f3bd` |
| workload.py | `d32bbf660efeba8b587160b0b4bfc9479a48a35c0daa79683ea19ebb676b237b` |

V1 的 30 秒迁移 deadline 失败、V2 的 JSON 记录交错失败均继续保留为 FAIL；修复后重新采集 V3，没有重写旧结果。V2 具体缺失的是 PID 326530、sequence 49 的 quiesce_begin：原始 task1.log 第 271–272 行与 iteration144 JSON 交错分裂。它不是时间窗或 sequence 重用问题，旧轮仍不能满足完整证据要求。

## 正确性和迁移安全记录

每个 task 的 iteration_complete 序列与目标 `1..N` 完全一致。allocation cohort 根据 `task×32 + buffer_index%23 + iterations×elementwise_repeat` 独立重算最终值、全量 float64 checksum，并逐项核对完整 min/max。96 MiB 含 6 个 16 MiB buffer，128 MiB profile 含 8 个；此次均在预览上限内，日志没有截断 extrema。flags-off 矩阵回归也独立重算三矩阵 checksum。全部相符。

25 轮原始 task JSON 未发现交错或解析失败。所有 sidecar quiesce_begin/end 均可按 PID/sequence 配对；实际使用的同步确认没有不成功或残留 in-flight 的情况。

| 独立核验项 | V3 合计 |
|---|---:|
| 正数成功 buffer-copy 操作 | 2,652 |
| 实际 copy 字节（各方向相加） | 51,472,498,688（47.9375 GiB） |
| 完整 whole-group Stop 事务 | 690 |
| coherent hybrid admission | 791 |
| 完成后 OS-dead Stop 例外 | 10 |
| 非零 in-flight 的 quiesce_begin | 7 |
| teardown cancellation | 0 |

每个 copy start 都有对应成功 end；实际 bytes 等于 planned bytes，duration 等于 end−start，无悬空 copy。核对的不只是 start 时刻：从 start 到 end 的整个区间，最近原子 active-set 为空，且区间内没有非空 active-set 事件。

每个 whole-group Stop 的结束 epoch 为开始 epoch+1；targets 与 acknowledged 集合一致且无重复。仍存活的每个目标，均在本次 Stop 时间窗内找到未重用的同 PID/sequence sidecar quiesce_begin/end，end 为 in-flight=0、sync_success=true。迁移 authorization 的源 PID 是该 epoch 已确认集合的子集，实际 copy PID 也在该集合内。10 个 OS-dead 例外都晚于对应 workload 的成功 complete。7 次非零 in-flight begin 最终正确变为零，补充了实际负载下 lease 排空路径的覆盖；少量样本仍不是所有竞争时序的证明。

791 条 admission 均具有完整 inventory，且 `managed_resident_bytes + pending_bytes + restore_bytes` 未超过当轮预算。所有 task group 在 max=1/2 时分别遵守相应许可数上限；各轮最终进程注册列表为空，未发现显式 hybrid_failure、hybrid_stop_failed 或 ERROR 严重级别记录。

所有保留的资源采样点中，GPU free 至少 5,006 MiB，WSL MemAvailable 至少约 4,482.4 MiB。它们高于实验安全下限，但离散采样不等于连续资源轨迹。

## 仅用未插桩对照重算性能

三种配置均为 3 个任务、每任务 96 MiB、500 次固定迭代、每轮 5 ms poll。temporal/hybrid 采用同一二进制、同一提交/暂停协议、FIFO 250 ms、共享 managed-residency 预算 288 MiB，差别为 active 上限 1/2。Native 是未被 sidecar 限制的参考，不受此 288 MiB 实验预算约束。

makespan 定义为 controller go 到最后一个 workload complete，包含最终校验，排除进程启动与 profiler export。原始单轮 makespan 如下，单位秒：

| Repeat | Native | Temporal max=1 | Hybrid max=2 |
|---:|---:|---:|---:|
| 1 | 3.174740029 | 10.652072944 | 5.549025276 |
| 2 | 3.147328198 | 10.615678361 | 5.320044798 |
| 3 | 3.168338922 | 10.708431309 | 5.361671747 |
| 4 | 3.189091773 | 10.611989715 | 5.530810634 |
| 5 | 3.152809839 | 10.828264717 | 5.314123964 |
| 中位数 | 3.168338922 | 10.652072944 | 5.361671747 |

| 指标（各 5 次中位数） | Temporal max=1 | Hybrid max=2 |
|---|---:|---:|
| 全轮总迁移字节（含初始化） | 5,402,263,552 | 2,818,572,288 |
| makespan | 10.652072944 s | 5.361671747 s |
| 有限任务完成速率 Jain | 0.9995620354 | 0.9550591154 |

相对此处的同协议 temporal 对照，Hybrid makespan 中位数降低约 49.67%，迁移字节中位数降低约 47.83%。Hybrid 仍比 Native 参考慢约 69.23%。这些是本轮固定 elementwise/polling 负载、受控 managed budget 下的结果，不能推导成所有模型、所有并发度或默认 Nixie 的收益。

迁移总量覆盖整轮 trace，包含初始化；makespan 仅覆盖 go→最后 complete，两者不是相同时间窗口。不能以全轮迁移总量直接推导 makespan 区间内的平均迁移带宽或全部耗时归因。

根据每任务固定迭代量除以 go→该任务 complete 的完成速率，独立重算 Jain 与 analysis 汇总相符：Hybrid 的有限任务完成均衡性明显差于 temporal。此指标既不是稳态 GPU 份额公平性，也不是配置等待上界的验证；不能只报告耗时改善而省略此权衡。

有些轮次 GPU→SHM 和 SHM→GPU 的总量不等，并不自动代表复制失败：完成任务后无需恢复的缓存 handle 可以随上下文释放。本次没有以两方向总量必须相等作为替代校验；采用逐操作成功、任务全量完整性和生命周期证据。

## 三个负例

以下 V3 负例也独立读取原始 task/daemon 日志：

| 负例目录时间 | 预期与实际记录 |
|---|---|
| 14:12:38 unsupported-and-second-thread | capture、async allocation、async free null、第二 host thread 提交均返回 801，原 tensor min/max/checksum 保持正确，进程退出 0 |
| 14:12:44 injected-sync-failure | 明确 INJECTED_TEST 与 sync_success=false；没有 Enable、没有 copy；测试按设计以 SIGTERM 结束阻塞进程 |
| 14:12:51 missing-sidecar-capability | 明确 capability/synchronization ack mismatch；没有 Enable、没有 copy；测试按设计以 SIGTERM 结束阻塞进程 |

三项最终注册列表均为空。后两项是有意阻塞后的预期拒绝，不计为普通任务退出 0 的正常实验，也不是实测物理驱动故障。

## 设备并发结论仍未建立

三组 profiler cohort 的任务均正常完成并导出 6 个 Chrome trace；逐个原始解析，每份有 13,208 个 cpu_op，**实际 kernel/cuda_kernel activity 均为 0**。因此不能以本轮 trace 证明设备内核重叠，也不能把零 GPU 记录解释为已证明“不重叠”。本机 profiler 声明支持 CUDA，不等于实际导出了 CUDA activity。

另只读核对 `diagnostics/20261023-142143-479529` 两份原始 Native 初始化诊断：LD_PRELOAD 为 null，现有 CUPTI 12.8.90 库存在，cuptiGetVersion 返回成功/API26；但 Subscribe 和 concurrent-kernel ActivityEnable 在原环境、显式加入同一现有库路径时都返回 `CUPTI_ERROR_INVALID_DEVICE`（2）。因此缺失 CUDA activity 并非仅在 Nixie 拦截环境出现。它是本机可重复的观测结果，不能据此断言已确定具体驱动/WSL 根因。

即使以后有实际 kernel 记录，独立 profiler 的 baseTimeNanoseconds 和 wall-clock anchor 只能建立名义对齐；还需对跨进程 CUPTI/host 校准误差给出独立界限，才能对短内核重叠作出可靠判断。本轮设备并发保持 UNMEASURED。3 组 profiler 耗时完全排除于上述 15 组性能比较。

## 允许与不允许的结论

本 cohort 支持：限定 API 范围内，多进程提交许可分组、完整组暂停后真实 GPU↔SHM 数据迁移、受控预算准入、完整数据一致性，以及对此固定负载的重复性能对照。

本 cohort 尚不支持：默认 Nixie 自然物理压力下的 Hybrid 行为、跨进程实际设备 kernel 同时执行、cuBLAS/torch.mm、CUDA graph/capture、async allocator、其他 host 提交线程或直接 driver/第三方 launch 的通用安全性；也没有新增本 cohort 的 SHM↔HostMem 证明。本轮不构成稳态 SM 份额公平性、交互 QoS 或普遍模型加速结论。

复核状态：**限定范围内通过，可用于本阶段报告；保留前述限制与旧失败证据。**
