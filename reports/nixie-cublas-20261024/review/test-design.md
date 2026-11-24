# cuBLAS 覆盖与真实应用正确性：验证设计

2026-10-24；只读审阅旧封存工作负载、当前 scheduler 和负例核验器后形成。本文是测试设计，不是已经执行的结果。未执行 GPU 工作、启动或停止 daemon、修改 runtime 或旧证据。

## 1. 已有代码提供了什么

- `src/sidecar/src/schedule/mod.rs` 的 `SubmissionPermit` 用线程局部深度支持嵌套；最外层 permit 计入 `in_flight_submissions`，嵌套 permit 不重复计数。`set_as_running` 在唤醒前预留 waiter 的 lease，避免 Enable/Disable ABA。
- Hybrid 的 Disable 先关闭提交门，再限时等待 lease 清零，最后通过原始 `cuCtxSynchronize` 同步单个可见 GPU 的 primary context。同步失败会保存不可恢复错误并拒绝后续 Enable。
- 现有 CPU 测试覆盖 lease 排空、未领取 grant、排空超时、第二主机线程、嵌套 lease。现有 GPU 负例覆盖 capture、异步分配/free、第二线程返回 801；另有同步故障注入和缺失 capability 的 fail-closed 测试。
- 上述协议只保护实际经过已覆盖包装器的入口。旧源码的 runtime launch hook 和 driver symbol 查询线索不能证明 cuBLAS 的真实 PyTorch 路径已被覆盖。

## 2. 最小阶段和通过标准

| 阶段 | 内容 | 通过标准 |
|---|---|---|
| A：装载与 ABI | 在新构建中做最小 `mm/addmm/bmm`、转置、非连续输入；覆盖真实应用实际使用的 dtype/形状 | 原始动态绑定日志显示消费者绑定到 sidecar；wrapper entry/return 记录出现；forward 指向真实 cuBLAS/cuBLASLt 库；所有 ABI 参数与官方或已安装头文件一致 |
| B：普通正确性 | Native 与 Nixie 无迁移、同 seed、同模型/数据/环境；单应用然后双应用 | exit 0；真实数值/状态比较通过；有实际 wrapper 命中；没有正字节 GPU↔SHM 复制；协议日志完整 |
| C：受控迁移 | 一个真实应用与小型压力任务，再验证双真实应用；逻辑预算逐步收紧、物理空闲保持现有阈值 | 应用 PID 存在正字节 D2H 和 H2D；每次复制前 fresh whole-group Stop/ACK；恢复后相同完整工作量与状态一致；不能只迁移伴随压力任务 |
| D：拒绝与回归 | 现有全部负例，增加新入口的第二线程和门关闭情形 | 规定返回码和 fail-closed 事件；不意外 Enable/迁移；无死锁、无残余注册进程 |

每个阶段先 smoke 再独立重启重复；不得用失败后的重跑覆盖原始 FAIL。调试运行与最终冻结构建分开列出。数值正确、库入口覆盖、协议安全、设备并行是四个不同结论；本轮不因前面三项通过而补写设备重叠。

## 3. 动态覆盖证据

最少保留每个新库/应用组合的一份 `LD_DEBUG=bindings` 原始日志（应独立证据 cohort，避免把其性能作为正式性能数据），以及 wrapper 的真实调用记录。记录 symbol、PID/TID、递增调用号、单调时钟、进入与返回、返回码、嵌套深度、计数 lease、转发地址及 `dladdr` 库路径。依次证明：应用消费者绑定包装器；包装器被调用；包装器转发真实库；数值工作完成。

`nm/readelf` 的导出列表只证明符号存在；`cuGetProcAddress`/`dlsym` 查询某个地址只证明该查询返回了什么。它们都不能单独证明 PyTorch 实际执行命中拦截。显式 `dlopen` handle、本地绑定、其他 symbol 版本等路径要按实际观察记为覆盖、拒绝或 UNKNOWN，不能宣称未知入口都自动拒绝。

同时记录 `/proc/<pid>/maps`、库 realpath/SHA-256、Torch/CUDA/cuBLAS 版本、sidecar/daemon SHA-256、Git diff 和环境。仅对已观测、已测试的 cuBLAS/cuBLASLt 入口作覆盖声明。

## 4. 外层 lease 的关键边界

外层 cuBLAS permit 必须在真实库调用前获得、在真实调用返回及相关元数据处理后释放。它只证明 CPU 的提交临界段结束；异步 GPU 工作是否结束，仍由 Disable 的原始 context 同步证明。必须保留：关闭门 → 排空外层与嵌套 lease → 原始 context 同步成功 → ACK → 迁移。

需要验证 Disable 在外层库调用尚未返回时不会 ACK；此时同线程库内嵌套 runtime 调用不能再次等待已关闭的门。嵌套调用不重复计数、外层不能提前释放、出错路径也必须释放。库内若触发需要 daemon admission 的分配，不得在持有外层 lease 时等待 Disable；现有代码会断言拒绝这类路径，真实应用 smoke 若遇到它必须保留失败并单独修复，不能通过忽略错误推进迁移。

单主机提交线程和 primary context 是现有协议边界。外层包装器本身不能证明闭源库不会在调用返回后从别的线程提交新工作；如观察到这样的行为，需要新增覆盖或明确拒绝。没有这样的证据时，只报告已测试库版本、应用调用模式的结果。

## 5. 真实应用校验应补的证据

旧 `real_app_worker.py` 初始化事件固定写 `backend='native'`。新 cohort 必须传入实际后端，保留是否有 `LD_PRELOAD` 以及已装载 sidecar 证据，防止日志错标。

- LLM：沿用固定模型 revision/权重、prompt、到达序列、种子、eager attention 与固定生成长度。逐请求比较完整 token ID 序列；另外保存一组完整逐步 logits 或预先定义的数值样本，计算最大绝对/相对误差。仅相同 argmax token 不证明全部数值一致。保存 cache 类型、dtype 与主要 tensor storage 范围。
- MNIST：固定样本顺序与优化器步数，比较每步 loss、最终 model+Adam state 摘要、有效样本数、测试准确率。checkpoint 在重新创建模型/优化器后恢复，比较恢复前后状态摘要及继续训练的最终摘要；记录 RNG 恢复信息。现有 `statehash` 遍历 model 和 optimizer，可以沿用；增加分项摘要使失败归因更直接。
- 迁移：在安全的应用 barrier 记录 model、optimizer、KV 等实际 tensor storage 指针与长度，并与 sidecar 管理分配和迁移 handle 区间关联。优先证明迁移的是应用会继续使用的工作状态。如果只知道应用 PID 被迁移却不知道迁移哪个状态，应如实限制结论；如果只有伴随压力任务发生迁移，不得称应用工作状态迁移正确。

无迁移 Nixie 的正确性先单独成立，再进入迁移；不能以 Native 旧结果借代新构建、新入口的验证。

## 6. 独立证据核验

旧 `validate_hybrid.py` 与点算术 `taskN.log` / `integrity` / 固定迭代 schema 强绑定，不能不加调整直接当真实应用验证器。建议复用独立协议检查逻辑，为新应用写薄适配层：以真实 result 的 PID/完成时刻建立 OS-dead 例外、以应用专用比较结果建立完整性证据，仍严格解析所有 sidecar/daemon JSON 记录。

对每次 GPU migration_start 核验：空 active set；相同 Stop generation 的所有 live PID 各有 fresh 且未复用的 quiesce begin/end；end 的 in-flight=0、sync_success=true；ACK 在 migration_start 前；真实 copy end 成功且正字节；下一次 Enable 在 restore 成功与 coherent admission 之后。缺失、破损、重复序号、未匹配事件均不能静默通过。

最终证据目录包括实验预声明、每轮命令/环境/元数据、完整 stdout/stderr、loader 日志、原始 daemon 和 sidecar trace、status/进程快照、资源采样、退出码、应用输出/状态摘要与比较报告、构建与测试日志、源码 diff、二进制和库 manifest、最终普通配置恢复记录。所有文件生成 SHA-256 清单，封存时重新逐项验证。

## 审阅来源

只读本地来源：旧 `artifacts/nixie-gap-study-20261023/scripts/real_app_worker.py`、`run_real_apps.py`、`inventory/api-and-baseline-audit.md`；旧 `artifacts/nixie-hybrid-20261023/scripts/run_negative_gates.py`、`validate_hybrid.py` 及 v3 负例原始日志；当前 `/home/biubiu/Nixie/src/sidecar/src/schedule/mod.rs`、`intercept_launch.rs`。本文没有把设计目标冒充测量结果。
