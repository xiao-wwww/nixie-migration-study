# Hybrid sidecar 提交与暂停协议

状态：实现已落盘，等待 root 统一 build 与测试；本文件不把待运行测试描述为通过。

适用范围：`NIXIE_HYBRID_MAX_ACTIVE=1` 和 `=2` 共同使用本协议，且必须显式设置共享 managed-residency budget。pilot 限定一个可见 GPU、单用户 host 提交线程、普通 CUDA runtime kernel / memcpy / memset 与同步分配器。两组之间只改变允许同时运行的进程数。

## 提交与 Disable 的边界

- Running 下取得 submission permit 的判断与 in-flight 增量位于同一个 scheduler mutex 临界区。释放 mutex 后才调用真实 CUDA API；permit 保留到实际调用及其 metadata 提交结束。
- Paused/Quiescing 下提交线程登记 ticket。Enable 在同一 mutex 临界区内将 ticket 标为 granted，并预先计入 in-flight，然后才唤醒 waiter、回复 RPC。即使 Disable 在 waiter 恢复 CPU 执行之前关门，也必须等待该已授予 ticket 被领取并归还。waiter 检查的是 ticket，而非可能经历 Running→Quiescing 的状态，避免 ABA 丢失唤醒。
- Disable 将状态置为 Quiescing，拒绝新的普通提交；用 Condvar 等待所有已授予 permit 清零。等待释放 mutex，不阻止已有提交更新 stats 或释放 permit。
- drain 最长等待 5 秒；超时为持久失败，后续 Enable 拒绝。drain 后不持 scheduler mutex 调用原始 driver context 选择与同步，不经过可能向 daemon 再次请求内存的 set_device 路径。
- driver 枚举、context retain、context selection、synchronize、context release 任一步错误都返回 Err。同步失败后也拒绝再次 Enable。原始 GPU synchronize 自身仍由外层实验超时监管，不声称 CUDA 调用可被本进程安全取消。
- 成功 quiesce_end 使用实际 CLOCK_MONOTONIC 时间，并携带 sequence、in_flight=0、sync_success=true。失败只发 sync_success=false，不产生成功 ACK。

## 分配器与锁顺序

每进程 Hybrid allocator mutex 串行化 cudaMalloc/cudaFree。顺序为 allocator mutex → 预算请求/等待 → submission permit → allocation-table mutex / tracker。不得先持 permit 再等待 allocator mutex，或先持 allocation-table mutex 再发送预算请求。

cudaMalloc 的资源初始化在预算请求前完成；预算 wait 直接返回已授予 permit，由 cudaMalloc 持有到 VMM allocation、mapping、table entry 与 tracker metadata 提交完成。不存在 Enable 返回后、permit 尚未保留而 metadata 尚未更新的间隙。daemon 仍必须在共享预算准入前 Disable 所有可能有未完成分配的 live PID，再采集 inventory。

小型 native allocation 也持提交 permit，但不计入 managed VMM budget；其物理资源仍受实验的独立 free-VRAM guard 约束。cudaFree 在持 permit 的情况下先做 driver context synchronize，再解除 VMM 映射。

TLS 记录当前线程是否已在提交 API 内部。嵌套 kernel/copy 提交继承外层 lease，不重新等待可能已关闭的 gate；permit 标为不可跨线程移动。重入 malloc/free 显式返回 NOT_SUPPORTED，防止拿着外层 lease 等待新的预算准入。未预期的 lease 内 memory reservation 触发 failclosed assertion，避免无界自锁。

Hybrid 第一次受保护的用户 CUDA runtime 调用绑定 std::thread::ThreadId；其他 host 线程的受保护提交、分配、释放与同步调用返回 801，controller/migration 使用原始 driver API 不参与绑定。memory reservation 还必须来自已绑定 owner，否则 failclosed。单线程限制是代码强制的受控范围，避免普通 Enable 授予另一 host 线程刚登记、尚未被 daemon 准入的 memory waiter。未来通用多线程实现需要按 request ID 绑定 memory grant，不能只依靠每进程 allocator mutex。

## 明确不支持的部分

- Hybrid 内 cudaMallocAsync、cudaFreeAsync、cudaStreamBeginCapture、cudaStreamEndCapture、cudaGraphInstantiate、cudaDeviceReset 返回 CUDA_ERROR_NOT_SUPPORTED。
- 修正真正的 cudaStreamBeginCapture 导出名；保留历史 cudaStreamCaptureBegin 别名。flags-off 保留原 capture 路径，不能据此声称其旧 Bool capture 协议已普遍安全。
- Hybrid 关闭 auto_idle；基于时间间隔的 Idle 消息不作为 GPU quiescence 证明。
- 本次不声称覆盖任意 driver API、自定义 CUDA context、capture 的所有扩展/后缀入口、peer/二维复制等其他 runtime API。pilot workload 必须使用已保护的 API 范围；不能把该实验结论外推为通用 CUDA 拦截正确性。
- 本机 cuBLAS 仅凭 cudaLaunchKernel hook 不能证明覆盖，见 cublas-symbol-audit.txt。Hybrid pilot 已选择 ATen pointwise allocation-only workload，排除 torch.mm/cuBLAS 路径；本次不加未经运行路径验证的 SGEMM wrapper。
- lease 证明 host submission 与 migration 边界有序，不证明两个进程的 device kernels 实际重叠；GPU 时间线/重叠证据须单独测量。

## RPC 接口

`common::rpc::Sidecar::schedule(params: SchedulingArgs) -> Result<ScheduleAck, String>`。

ScheduleAck 字段：protocol_version:u32、hybrid_max_active:Option<u32>、single_host_thread:bool、in_flight:usize、synchronized:bool。Hybrid 成功回复 version=1、匹配的 max_active=1/2、single_host_thread=true；Disable 只有 drain+真实同步成功才回复 synchronized=true、in_flight=0，Enable 的 synchronized=false。flags-off 版本0、max_active=None、single_host_thread=false，Disable 成功同步才 synchronized=true。

tarpc 客户端调用结果为 `Result<Result<ScheduleAck, String>, RpcError>`，daemon 必须检查 transport 和 sidecar 两层结果，并验证 Hybrid 能力字段，防止 child 丢失环境开关而走无 lease 的旧路径。sidecar 内部 CallParameter 同步为 Result；控制通道缺失响应也返回 Err，不能 unwrap_or_default 伪造成功。

仅负例允许 `NIXIE_HYBRID_TEST_FAIL_SYNC=1`：Disable 在完成 drain 后、任何 driver sync 调用前返回带 INJECTED_TEST 标记的 Err，并持久拒绝后续 Enable。它是人为注入的协议失败，不是测得的 CUDA 硬件错误，不计入性能实验。

## 待 root 执行的验证

新增纯 CPU 单元测试位于 sidecar schedule::submission_tests：

1. Disable 等待已在途提交归还，同时不持状态 mutex。
2. Enable 预留尚未被 CPU waiter 领取的 ticket；随后 Disable 不能先行 ACK。
3. 无法归还的授票导致超时，后续 Enable 拒绝。
4. gate 关闭后的嵌套提交继承外层 lease，计数不会重复或提前归零。
5. 第二个 host 提交线程被拒绝，既不能更换 owner，也不能作为 memory reservation owner。

集成负例需要分别验证 capture/async allocator 返回 801、不发生 allocation entry 变化；模拟/注入 Disable sync 失败后无成功 ACK、无 eviction 和 Enable。还需 flags-off Native/Nixie 正确性回归、max-active=1/2 相同输入回归、每次 GPU→CPU source migration 的 PID 已有最近成功 quiesce 序列且不在 protected active set，以及最终逐元素/校验和、退出码、真实复制事件验证。

active-set 保护由 daemon 实现：只有成功 Disable ACK 后才能从受保护集合移除；源 GPU migration plan 的所有 donor 都必须具有当前有效的 quiescence 证明，最终执行前再验证不能含运行 PID。任一失败必须停止本轮 migration/admission，不能按旧单 active_pid 字段推断其他进程已停止。
