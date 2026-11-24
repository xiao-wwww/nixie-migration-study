# WSL 退出阶段同步异常审计

状态：诊断复现捕获精确故障，修复后正式 5 轮 GPU 回归全部通过；离线整合覆盖 11 轮，原失败结果均保留。构建与 GPU 复查由主执行代理执行，旧证据包只读。

## 原始两轮证据

`previous-two-exits.json` 由只读脚本提取，记录原日志 SHA-256、行号及相关 Stop/OS-dead 事件。

| 原始运行 | 进程 | 失败序号 | 完成到失败 begin | 失败 end 到 daemon 确认退出 |
|---|---:|---:|---:|---:|
| 20261024-021912-076708-nixie-seed21-pressure100 / train | 577738 | 116 | 288.636 ms | 67.920 ms |
| 20261024-022033-378748-nixie-seed20-pressure100 / llm | 586076 | 68 | 384.915 ms | 11.570 ms |

两次 begin/end 都记录零个在途提交。旧版把枚举、retain、选择、同步、release 的任一失败压缩成 `sync_success=false`；日志没有原始 CUDA 错误码。因此无法追溯确证旧两次错误具体来自哪一步。重跑能确认同类故障机制，不能给旧日志补造错误码。

## 诊断变更

仅在 `src/sidecar/src/schedule/mod.rs` 添加 `quiesce_cuda_stage`，记录 sequence、PID、Linux TID、monotonic 时间、阶段、CUDA 数值/符号错误码、已取得的 context 地址。执行顺序、lease 栅栏、暂停状态、失败后禁止 Enable 及 RPC 结果都保持原样。context 选择失败现在如实命名为选择失败。

主执行代理独占所有 GPU 运行、daemon 和构建操作。本代理仅编辑/审阅源码与读取日志。

## 修复评估原则

1. `CUDA_ERROR_DEINITIALIZED` 的官方含义是驱动正在关闭，不等于进程已死亡，也不是 DMA 已停止的证明。任何失败都不得生成同步成功 ACK。
2. 原 daemon 已在 Disable 失败后短暂等 OS 确认退出；只有 OS 死亡才可取消该进程。需要明确记录等待和取消，并从后续迁移授权集合中剔除退出 PID。
3. 审计另发现迁移代码目前把 DEINITIALIZED 当作 `AlreadyFreed` 并清空 allocation 表。该推论比官方语义强，必须改为保留元数据、返回不保证静止的失败，并由 daemon 隔离 SHM 到 OS 确认死亡。
4. 不依据应用自行打印 `complete` 消除同步义务；不凭 CUDA 错误码单独宣布退出。
5. 未采用 atexit/fini 的回调顺序作为同步保证，也未要求 PyTorch 显式调用私有 finish。这些做法不能可靠覆盖 CUDA 动态库退出顺序。

官方依据：[NVIDIA CUDA Driver API](https://docs.nvidia.com/cuda/archive/12.9.0/cuda-driver-api/group__CUDA__CTX.html)、[NVIDIA cuda.core 错误处理说明](https://nvidia.github.io/cuda-python/cuda-core/latest/error_handling.html)。这里引用前者区分上下文同步与错误返回，后者说明 DEINITIALIZED 属于驱动关闭阶段；它们不能单独证明本次实测故障原因。

## 精确复现与归因

诊断版保持原控制语义，第三轮 `20261024-023932-370704-nixie-seed22-pressure100` 捕获 PID 606050、TID 606263、sequence 69：`device_enumeration` 返回 `CUDA_ERROR_DEINITIALIZED`，数值 4，monotonic_ns=284706116152479，context=0x0。失败在 `cuDeviceGetCount`，尚未 retain/select context，也未调用 `cuCtxSynchronize`。因此该复现不是“矩阵计算过程中 CUDA 同步算错”，而是控制线程在驱动退出窗口还尝试执行 Disable。原布尔字段将这类前置阶段失败统称同步失败。前两轮原场景均 strict PASS；第三轮实际任务退出码全 0，strict FAIL 被保留。

实测码和官方 API 语义一起支持“驱动关闭与异步 Disable 竞态”。无法从这一次枚举返回推断哪个 CUDA 动态库回调首先关闭驱动，也不能断言所有旧两轮同为码 4。

## 安全修复

- `schedule/mod.rs`：失败后 Enable 和再次 Disable 都拒绝，不再次进入 CUDA；如果 select/synchronize 得到码 4，跳过退出中的 CUDA cleanup 调用。失败事件仍保留 `sync_success=false`。
- daemon `schedule/scheduler.rs`：记录 `hybrid_schedule_wait_for_exit`、`hybrid_schedule_cancelled_os_dead` 或 `hybrid_schedule_exit_timeout`，保留原错误、wait 时间关联、明确 `synchronized=false` 和 `migration_authorized=false`。仍以 `/proc` 确认死亡为取消前提，存活超时保持失败。Stop trace 新增 `quiesced_pids`；返回给迁移的授权集合排除所有 OS-dead PID。旧 `acknowledged_pids` 为兼容仍表示已解决的 Stop 目标总集，必须和 dead/quiesced 字段联合解读。
- `memory/streaming.rs`：所有码 4 分支、后续排队请求均返回 `Failure{quiescent:false}`，保留 allocation 表、event、restore allocation 等资源；不再把关闭过程误当成 `AlreadyFreed`。daemon 现有不确定 DMA 路径持有 SHM 到 OS 死亡。该保守迁移失败会令对应迁移任务失败，未增加隐式重试或把故障改写成成功。

新增 4 项 Rust CPU 测试（daemon 2、submission 1、migration response 1），已在 `builds/20261024-024739-638242` 统一构建中通过；release build 成功。新增只读验证器 `validate_shutdown_cancellation.py` 保留严格报告，只允许精确关联的码 4、零 lease、实际退出码 0、daemon 等待/OS 死亡、匹配 Stop、dead PID 排除 DMA 授权、无后续 CUDA/Enable/DMA，且不依赖 `complete`。16 项 Python CPU 对抗测试通过，包括无 `complete` 的正例，以及仍存活、其他 CUDA 错误、缺错误码、非零 lease/退出码、伪造同步成功、缺 OS-death、后续 Enable/DMA、错 Stop、重复失败、无成功 ACK、无关严格错误等负例。

## 修复后 GPU 分支实测

`20261024-025014-688896-nixie-seed20-pressure100` 实际触发修复后的退出路径。PID 623535、sequence 67 在 `device_enumeration` 返回码 4，failure_ns=285347733839916；daemon wait_ns=285347733932601、OS-dead cancel_ns=285347745220640。约 11.381 ms 后 OS 确认退出，明确记录 `synchronized=false`、`migration_authorized=false`，后续 Stop 的 `quiesced_pids` 排除该 PID，无后续该 PID 的 CUDA 提交或 DMA。三任务实际退出码均 0。

首次控制器把 daemon.stdout.log 与 daemon.trace.log 同时传入，导致同一 wait/cancel 事件被计为两次，生成原 `results.json` FAIL。两份日志的事件 payload 和 monotonic_ns 完全相同，这是证据输入错误，原 FAIL 与原日志均保留。`shutdown-single-stream-validation.json` 只读取三任务日志及唯一 daemon.trace.log，独立核验 PASS，嵌套 strict_report 仍明确 FAIL（码 4 不是同步成功）；47,518 次 cuBLAS 调用、284 对成功同步、一次经过 OS-death 证实的终止取消。

验证器默认只选择 daemon.trace.log；若显式选择双流则直接记录明确的输入错误，不进行自动去重掩盖真实重复事件。新增双流负例和默认单流正例后，17 项终止取消 CPU 测试通过。无需更改 runtime 或重新构建。

## 正式回归与证据索引

`exit-fix-verification-summary.json` 记录后续 5 轮：seed20/21/22（limit=2）、seed20（limit=1）、seed20 checkpoint 恢复（limit=2）均通过数值比较及协议校验。两轮再次自然触发码 4，分别在 11.315158 ms 与 33.821718 ms 后取得 OS-death 取消；加上首轮单流复核，共 3 次修复后实测。所有失败尝试仍为 `sync_success=false`，这些失败 PID 后续 CUDA、Enable、迁移活动与迁移授权计数均为 0。

`analysis/exit-lifecycle/` 包含逐轮 CSV/JSON、精确事件与源行号、原始输入 SHA-256、中文 README 及退出时序 PNG/PDF，完整覆盖 2 轮原异常、3 轮诊断、1 轮原双流输入失败和 5 轮正式回归。图中的 complete 仅作时间参照，不参与合法性判定；旧轮 OS-death 由 Stop 事件给出，修复后由显式取消事件给出，不将两者时间差用于性能排名。

`review/exit-sync-boundary-review.md` 记录失败后保持隔离、OS 死亡授权、阻塞 worker 排空与 streaming DEINIT quarantine 的源码边界审查。**截至上述五轮同步退出回归的阶段结论**：修复后的同步退出取消分支已实测；当时迁移过程中 DEINITIALIZED 的保守隔离分支尚未由 GPU 故障触发，仅有 CPU 响应/既有隔离测试，不能写成已做真实 DMA 故障注入。后续新增迁移退出覆盖如下，不能用它追认此前各轮曾触发该分支。

## 后续证据更新：040544 自然退出触发迁移取消

后续 `20261024-040544-476320-quantum-tuning-w10240-s20-n2` 的 cycle 55 在真实 GPU 运行中自然触发了迁移退出路径：PID 968722、TID 969365、allocation `17<1>` 的已提交 D2H 在 **destroy migration event** 阶段返回 CUDA_ERROR_DEINITIALIZED (4)。daemon 保留原 `Failure / quiescent=false`，从原 Failure 到实际 OS 死亡证明等待 **122.574281 ms** 后，才将该条目取消；随后 allocation `23<1>` 作为同一已死亡所有者的剩余计划项，在没有新 RPC 的情况下取消。两项取消的复制字节均为 0，不产生无效 SHM ready，也不改写为成功复制 ACK；两项各 128 MiB 的 `ProcessExited` 容量 token 与实际复制分别统计。

这与前文的 **Stop/Disable 同步失败后取消** 属于不同覆盖：前文排除失败 PID 的迁移授权；040544 则记录一项已经提交的 D2H Failure，以及一项随后未提交的计划取消。另一 PID 967078 在取消后完成两项 H2D，整个 cycle 的 tracked worker 排空后才 Enable，并继续完成剩余评估/状态导出和应用收尾。两任务完整数值比较通过、退出码均为 0，独立 terminal gate 为 `PASS_OS_DEAD_NO_COPY`、backend-order 为 `PASS_ORDERED_EVIDENCE`。另一 PID 的最后训练 step 早于本次取消，因此不能把后续收尾描述为新增训练 step 吞吐。

精确事件、行号、原始文件 SHA256 与结果见[已死亡进程的迁移取消审计](dead-owner-transfer-cancellation.md)及[040544 独立原始证据提取](../analysis/exit-lifecycle/terminal-gpu-040544.json)。034034 迁移退出导致整轮终止的原 FAIL、035700/035903 未触发终端取消的覆盖边界，以及 040544 旧 storage checker 因无法识别无 RPC 取消而留下的原 FAIL 均保持不变；后续检查另行记录，不覆盖或删除旧结果。

040544 是**自然退出窗口中的真实分支触发，不是主动故障注入**。依据 streaming 源码控制流，event destroy 位于成功的 `cuEventSynchronize` 之后；这属于源码推断，不能补造日志中未记录的 CUDA 成功事件。该证据覆盖退出时 event 清理失败后的 OS-dead/no-copy 取消，尚不能证明任意在途 DMA 故障、物理页生命周期或主动注入 CUDA/DMA 故障均已验证。
