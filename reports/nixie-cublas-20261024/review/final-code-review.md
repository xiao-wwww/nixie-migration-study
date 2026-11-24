# cuBLAS v4 最终代码与证据审查

审查日期：2026-10-24。本审查只读；未修改仓库、运行 GPU 或调整 daemon。审查的是 `baseline-v3/source-final` 至本轮代码的增量，以及审查时已落盘的实验结果。运行仍可能继续，后续实验不能被自动计入本文；代码与控制器的审查快照 hash 在 `final-code-review-source-hashes.json`。

## 审查结论

在固定 cuBLAS 12.8.4.1、六个明确入口、单 host 提交线程、单可见 device 0 primary context、eager 执行的已测边界内，未发现阻断本轮正确性结论的新 ABI 或 lease 生命周期缺陷。**可接受有界覆盖与真实应用一致性结论；不得升级为通用 CUDA/cuBLAS 全覆盖或任意未知路径自动拒绝。**

有两项需要在报告/控制器处理：首个低预算迁移实验并未命中任何已记录模型/Adam 存储；探针控制器的顶层状态未吸收子验证器失败。它们分别限制迁移归因结论和自动汇总可靠性。

## 发现

### F1：不能把当前 cap112 结果称为模型/Adam 状态迁移证明

优先级：P1（若最终报告作此声称）。证据：`real-app-runs/20261024-020735-857615-nixie-seed20`。

该运行的应用输出与 Native 比较为 PASS；cuBLAS 及调度协议验证为 PASS；41 次正字节、成功配对的迁移均真实存在。但 `application-storage-validation.json` 为 **INCONCLUSIVE**，`state_attributed_operations=0`，不是 PASS。

独立核对原始 allocation_map、storage_manifest 与 DMA 记录得到：

| 应用 PID | 实际迁移 handle | 次数 | 已记录模型/Adam 所在 handle |
|---|---|---:|---|
| 541557 / LLM | `6<1>`，32 MiB | 21 | 模型参数 `1<1>` 至 `5<1>` |
| 541570 / training | `2<1>`，32 MiB | 20 | 模型/Adam `1<1>`、`3<1>`、`4<1>` |

两侧没有相交。76 个 LLM 参数名称、6 个训练参数名称、12 个 CUDA optimizer-state 名称均没有完整双向覆盖。被迁移块与 `CUBLAS_WORKSPACE_CONFIG=:4096:8` 的 32 MiB workspace 大小及分配时序一致，但 workspace 的对象身份没有专门 manifest，因此“工作区”在此仍是合理推断；可直接证实的是“迁移块没有覆盖已记录参数/Adam 存储”。

可报告：两个真实应用在发生进程内 GPU↔SHM 迁移时仍与 Native 完全一致。不可报告：模型权重/Adam 参数字节已完成迁出、恢复且验证。若后续运行改变 workspace/cap 以命中目标存储，应保留新 cohort 与匹配 Native 基线，不降低归因验证标准。

### F2：probe 顶层 PASS 没有合并 call_validation

优先级：P2。位置：`scripts/run_cublas.py:45`、`:54`。

`probe()` 由任务退出码先设 `result.status`，之后写入 `call_validation`，但不会在该验证失败时把顶层状态改为 FAIL。主入口的 assert 确实会停止整批执行，但已经写出的单次 JSON 可以出现顶层 PASS / 子验证 FAIL；只读汇总若只读取顶层会误报。建议把最终状态合并所有必需检查，保留子报告与错误。

已抽查的成功探针子验证均为 PASS，首次 RTLD_NEXT 失败的顶层也是 FAIL，所以这项缺陷**未推翻当前列出的成功运行**。修复可通过离线汇总/故障注入验证，无须为此重跑 GPU。

### F3：未知 cuBLAS/Driver 路径不是全局 fail-closed

性质：支持边界；若以通用安全门禁部署则是 P1 设计缺口。

本模块只导出六个计算入口。其他 cuBLAS 函数、`_64`、pointer-array batched API、显式 `dlsym(vendor_handle, ...)` 所获原函数、静态链接、其他 namespace、直接 driver 提交不经过这些包装器；它们并不会因为设置 coverage flag 而自动被拒绝。辅助配置 API 也没有一般性跨线程拦截。

`NIXIE_CUBLAS_COVERAGE=1` 表示启用这六入口的保护，不表示应用被完整认证。框架实际路径的绑定证据、模型/数据/版本/代码 hash 与逐次 wrapper 记录必须一起限制声明。`cudaGraphLaunch` 的新拒绝覆盖该 runtime 符号；直接 `cuGraphLaunch` 或从 driver 取得的地址仍不属于这项门禁。

## 增量代码核查

| 增量 | 观察及判断 |
|---|---|
| `intercept_cublas.rs`（新增） | 六个 LP64 typed ABI 与本机 headers 一致。classic stride 为 i64，维度/ld/batchCount 为 i32；Lt workspace size 为 usize。不存在全局 dlsym / cuGetProcAddress hook。 |
| 原函数定位（约71行） | RTLD_NEXT 未找到时只 NOLOAD 两个固定 SONAME；成功 handle 保存在 static OnceLock，未 dlclose。两条路径均经 dladdr basename 检查；地址缺失/归属错误/递归均拒绝。 |
| gate 与 scope（约234–296行） | owner / opt-in / primary context 检查在真实调用前；preflight 在 permit 持有期间；外层 scope 在真实函数返回后才 drop，exit 日志先于 permit 字段释放；复用 v3 同线程嵌套计数逻辑。 |
| `intercept.rs:226` allocation_map | 仅增加观测，记录当下表锁保护下的地址、长度、代际 ID；没有改变迁移策略、预算或分配路径。不能仅凭该事件推断 PyTorch 子分配的对象生命周期，需结合 worker manifest/invalidation。 |
| `intercept_launch.rs:68` Graph | 新增 Hybrid 下直接返回 801，修补了 v3 runtime cudaGraphLaunch 入口仍可能前进的问题；普通模式原路径保留。 |
| `lib.rs:31` | 注册新拦截模块。daemon 可执行文件 hash 保持 v3，sidecar hash 随新模块改变。 |

RTLD_NOLOAD 的修复已解决真实首次失败。仍有可改进的诊断点：resolver 没有保存 dlerror 细节、零地址/缺库也被 OnceLock 缓存；RTLD_NEXT 找到错误归属时直接失败而非再回退。固定 PyTorch 先加载依赖的本次路径未触发这些兼容性情形，因此不列为本轮结果的阻断项。basename 的数字后缀并未严格验证；当前实际 DSO 路径与封存 hash 可用于绑定本轮证据。

## 已核验的结果与其含义

1. `diagnostics/20261024-020229-131667-gemm_probe-nixie`：真实 FAIL，0 个完成调用，RTLD_NEXT 查不到原函数。失败未被抹去。
2. `diagnostics/20261024-020331-605200-gemm_probe-nixie`：PyTorch FP32/FP16 的 mm/addmm/bmm 正确，6 个实际调用覆盖 Sgemm_v2、GemmEx、SgemmStridedBatched、GemmStridedBatchedEx 四符号。
3. `diagnostics/20261024-020719-408911-cublas_direct_positive-nixie`：SgemmEx 与 LtMatmul 各 1 次，8×8 数值对照通过。它们是直接 typed fixture 的通过，不能表述成这两个符号已经由本轮真实模型自然触发。
4. 五个负向 fixture 为缺 opt-in、device scalar、第二 host 线程、stream capture、runtime graph launch；前四项有真实 sidecar reason 匹配，graph 项以确认目标位于 sidecar且返回801作证。该五项不等于全部拒绝组合穷举。
5. 全部驻留 cap512、seed20/21/22 的 4096-step training + 24-request LLM 三轮，每轮 47,518 个完成 cuBLAS 调用，call/protocol/native-comparison 均 PASS。比较覆盖每步 loss、最终模型+Adam完整状态 hash、每个生成 token及整条末位置 logits hash、训练准确率；小模型、短生成、eager、同步密集的边界必须保留。
6. 已抽查 cap112 limit1 seed20、limit2 seed20、limit1 seed21 的运行与 Native 比较均 PASS。只有上文指定的 seed20 limit1 原始归因已在本审查逐项检查；其他或后续状态归因不得由它类推。

代码中的训练 checkpoint 恢复逻辑保存并恢复模型、optimizer、step 与 CPU/CUDA RNG，并在重建前后比较模型+optimizer hash；本审查截止所列数据尚未包含已完成的 resume 运行，因此这里只确认实现方式，**不预先宣告 checkpoint 新实验通过**。

## 允许的最终表述

“在本机固定环境及已封存的两项 eager 真实应用中，六个明确 cuBLAS 入口完成有界拦截验证；实际使用入口在 Nixie 下运行，并通过与匹配 Native 的严格结果比较。已观察到真实 GPU↔SHM 传输与成功暂停同步。具体模型/优化器存储是否被迁移，以独立地址/生命周期归因报告为准。”

不据此宣称物理显存超额使用、全部 CUDA API覆盖、设备kernel重叠、MPS组合正确性、性能改善或完整任意应用状态迁移。
