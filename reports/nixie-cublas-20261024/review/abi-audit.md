# WSL cuBLAS 覆盖独立 ABI / 同步审计

日期：2026-10-24（Asia/Shanghai）。性质：静态源码、已安装头文件和官方文档审计；本审计未运行 GPU、启动 daemon、安装依赖或修改仓库。候选代码仅保存在本目录 `intercept_cublas.rs.candidate`，是否采纳及其运行结果应由主实验报告另行记录。

## 结论与适用边界

对固定 PyTorch 2.9.1 / cuBLAS 12.8.4.1 的已知 GEMM 路径，**在六个 cuBLAS 公共计算 API 外层持有现有 submission lease 是可实施的有界补丁**。它使 Disable 必须等待整个库调用返回，再执行现有主 context 同步。它不依赖 cuBLAS 内部一定经过 `cudaLaunchKernel`，也不要求全局替换 `dlsym` 或 `cuGetProcAddress`。

此判断不是“全部 cuBLAS / Driver API 已透明覆盖”：未导出入口、静态链接、显式 DSO handle 查找、深绑定、不同 namespace、CUDA Graph 重放及任意直接 driver 调用仍可能绕开这六个符号。必须通过每个真实应用的实际动态绑定、包装器日志、退出码和数值状态共同验收。无 GPU 活动时间线时仍不得声称设备执行重叠。

## 1. ABI 核对

权威本地头文件为 `/home/biubiu/nixie-test-venv/lib/python3.10/site-packages/nvidia/cublas/include/cublas_api.h` 与 `cublasLt.h`，版本宏 **12.8.4.1**。原文件副本和 SHA-256 在 `reference/` 与 `abi-source-manifest.json`。这里执行的是 WSL Linux x86_64 ABI，不是 Windows DLL ABI。

| 入口 | 本地声明位置 | Rust ABI 关键点 |
|---|---:|---|
| `cublasSgemm_v2` | cublas_api.h:3048 | handle 指针；转置 enum、m/n/k、ld 均 i32；alpha/beta 为 const f32 指针 |
| `cublasSgemmEx` | cublas_api.h:3298 | alpha/beta 仍为 const f32 指针；A/B/C 为 void 指针并分别带 cudaDataType i32 |
| `cublasGemmEx` | cublas_api.h:3334 | alpha/beta 为 const void 指针；末尾 computeType 为 cublasComputeType_t i32，再跟 algo i32；不要误用旧 C++ 重载语义 |
| `cublasSgemmStridedBatched` | cublas_api.h:4650 | strideA/B/C 为有符号 64 位 long long；m/n/k/ld/batchCount 仍 i32 |
| `cublasGemmStridedBatchedEx` | cublas_api.h:4882 | void 矩阵指针与各自 dtype；strideA/B/C 为 i64；batchCount、computeType、algo 均 i32；FP16 bmm 候选路径 |
| `cublasLtMatmul` | cublasLt.h:994 | 所有 handle/descriptor/algorithm 指针保持 opaque；C 为 const、D 可写；workspaceSizeInBytes 为 usize；末参 stream 指针 |

返回值是 `cublasStatus_t` 的 i32；拒绝状态为 **15**，不是 CUDA runtime 的 801。普通模式原状态原样返回。`_64` API 是独立符号，不能拿本候选的 LP64 函数指针代用。[NVIDIA cuBLAS 12.8，64-bit Integer Interface](https://docs.nvidia.com/cuda/archive/12.8.0/cublas/index.html#bit-integer-interface)

官方 PyTorch v2.9.1 `CUDABlas.cpp` 中存在上述五类调用（本地快照行 593、1045、1143、1165、1209、1683 等）；这是路径候选的静态依据，不替代本机二进制绑定证据。`CublasHandlePool.cpp:295–307` 明确在获取 handle 后设置当前 stream，并从 PyTorch allocator 获得外部 workspace 后传入 cuBLAS；workspace 在 GEMM 外层 lease 之前分配，有利于避开本轮保留的“活动 submission 中禁止新内存 admission”限制。[PyTorch CUDABlas.cpp](https://github.com/pytorch/pytorch/blob/v2.9.1/aten/src/ATen/cuda/CUDABlas.cpp)；[PyTorch CublasHandlePool.cpp](https://github.com/pytorch/pytorch/blob/v2.9.1/aten/src/ATen/cuda/CublasHandlePool.cpp)

## 2. 现有 lease 的实际契约

检查对象：`src/sidecar/src/schedule/mod.rs`、`intercept.rs`、`intercept_launch.rs`、`cu_api.rs`。

- 外层取得 permit 后增加进程内 admitted submission 计数；同线程嵌套只增加 TLS depth，不再次进入可能已关闭的 gate，内层 drop 不减少外层计数。`PhantomData<Rc<()>>` 禁止 permit 在线程间移动。
- 已绑定的单 host 提交线程是实验边界；第二线程被 `hybrid_api_allowed()` 拒绝。新 cuBLAS 入口也必须调用它，不能只在内部 runtime API 偶然经过时才检查。
- Enable 在唤醒线程前预留 ticket 对应计数，避免 Enable → Disable 的 ABA 窗口；外层 cuBLAS 可以复用该设计。
- Disable 先置 Quiescing、等全部外层调用退场，再在控制线程 retain device 0 primary context 并 `cuCtxSynchronize`；同步成功才确认可迁移。失败必须沿用 fail-closed，不得改成“记录警告后继续”。
- 主 context 同步只保护该 context，故新包装器必须检查恰好一个可见 GPU，当前 context 确实为 device 0 primary context。检查不能静默切换应用 context。
- 持 lease 时现有 `cudaMalloc` / `cudaFree` 会拒绝嵌套 admission；`cudaMallocAsync` / `cudaFreeAsync` 在 Hybrid 中不支持。这些限制不能通过临时关闭 Hybrid 或释放外层 lease 绕过。

异步 GPU 执行本身不要求把 lease 持到 kernel 完成：它保护 host 提交区间，之后由关闭 gate + primary-context 同步提供完成边界。前提是标准 cuBLAS 操作已在 API 返回前提交到给定 context/stream。对于库内另一个 host 线程在返回后继续提交、回调中提交、外部 producer/consumer 或其他 context，当前协议没有一般性证明；不得扩大支持声明。

## 3. 候选模块的保守门禁

候选实现六个 typed symbol wrapper；真实转发使用 `RTLD_NEXT`，记录 `dladdr` 结果；原函数地址若缺失或解析成自己则直接拒绝，不改写全局符号解析器。`cublas_enter` / `cublas_exit` 使用同一 call_id，exit 日志仍位于 permit 生命周期内；拒绝包含 reason。

enter / exit / resolve 的 schema 包含 `symbol`、OS `tid`、实时 `context` 十六进制地址、`primary_context`、`primary_context_verified`、`context_query_success`、`forward_path`、`forward_address` 十六进制地址。退出时重新读取 current context，不能仅复制进入时的值来假定 context 未变。普通透传不验证主 context，因此该模式的 `primary_context_verified=false` 是预期值。

Hybrid 仅在 `NIXIE_CUBLAS_COVERAGE=1`、提交线程检查、primary context 检查全部通过后进入 lease。非 Hybrid 路径跳过门禁，直接原样调用。只有普通 host scalar 模式进入当前 pilot；device scalar 模式本身不必然不安全，但其额外 residency/lifetime 契约尚未验证，因此本轮拒绝。[NVIDIA Scalar Parameters](https://docs.nvidia.com/cuda/archive/12.8.0/cublas/index.html#scalar-parameters)

cuBLAS stream 由 `cublasGetStream_v2` 获得；Lt 使用 API 显式 stream。`cuStreamIsCapturing` 非 NONE 或查询失败均拒绝。Graph capture 本身会改变系数读取与工作区行为，故不能只检查“这次调用返回了成功”。[NVIDIA CUDA Graphs Support](https://docs.nvidia.com/cuda/archive/12.8.0/cublas/index.html#cuda-graphs-support)

Lt 当前仅允许 FP32/FP16/BF16 矩阵、FP32 scale/compute 系列及 default / bias / ReLU / GELU 普通 epilogue。AUX、梯度 epilogue、FP8 scale/amax、atomic sync counter 指针、device vector scalar 均拒绝；descriptor 查询失败也拒绝。允许的 bias 与工作区仍依赖进程整体 residency + Disable 同步，而不是逐指针的依赖追踪。

已对本机 `cublasLt.h` 执行独立正则核对，15 项属性编号全部匹配，见 `lt-attribute-verification.json`（含头文件 SHA-256）。额外指针属性依次为 AUX=11、A/B/C/D scale=17/18/19/20、AMAX_D=21、AUX scale/amax=23/24、atomic in/out=29/30；候选数组每项均写明正式 enum 名。

## 4. 必须披露的剩余风险与验收证据

1. **动态入口覆盖**：用真实 PyTorch 执行保存 `LD_DEBUG=bindings` 或等价绑定证据，核对实际六个符号指向 sidecar，原地址指向预期 cuBLAS DSO。只看到导出符号或正确计算不够。保存 cuBLAS、libtorch_cuda、sidecar 文件 hash。
2. **初始化与内存**：第一次调用可能隐式分配资源。保存初始化失败，区分 allocator 拒绝、缺符号、descriptor 查询错误；先用小规模真实应用验证，不改变系统驱动。
3. **负向测试**：coverage flag 缺失、第二 host 线程、device scalar 模式、capture 路径至少各一项。拒绝应在真实 cuBLAS 调用前，状态 15 + reason，无成功 enter/exit。测试 fixture 要确保触发的是包装器而不是 Python 自己先拒绝。
4. **暂停边界**：交叉比对每个成功 cuBLAS enter/exit、quiesce_begin/end 和迁移事件；quiesce_end(sync_success=true) 不得在被计数的外层调用退出之前。已调用进程还未退出时，不得用“进程已死”例外掩盖失败。
5. **真实应用一致性**：LLM 固定输入、权重和生成设置比较输出 token / logits；训练比较每步 loss、最终模型参数、Adam 状态，以及分段 checkpoint 恢复。至少在同协议 max_active=1 与 2 下分别检验，记录是否真的发生迁移；全部驻留成功不能证明迁移正确。
6. **现存 Graph 边界缺口**：当前 `cudaGraphLaunch` 仅 owner 检查后获取 permit，未像 capture/instantiate 入口直接拒绝 Hybrid。已通过其他入口创建的 graph 仍可能进入，故本轮若声称 Graph 一律拒绝，需要独立修补并负测；否则必须明确它未受完整门禁覆盖。
7. **未经覆盖入口**：SGEMV、其他 GEMM families、指针数组 BatchedEx（不同于已覆盖的 StridedBatchedEx）、_64、直接 driver、cuDNN、NCCL、静态 cuBLAS 不在这六个入口的覆盖声明中。实际应用新增任一此类路径，应停止扩大结论并记录待审计项。

## 5. 审计过程状态

只读 source/header 查询与官方 reference 下载完成；候选模块已生成。尝试仅对候选文件执行 `rustfmt --edition 2024`，本地 stable toolchain 缺少 rustfmt 组件，命令退出失败；遵循本审计不安装约束，未安装该组件。因此候选**尚未被本子任务编译/格式检查验证**，主流程须编译并测试后再采纳。该工具缺失不构成 ABI / GPU 实验结果。
