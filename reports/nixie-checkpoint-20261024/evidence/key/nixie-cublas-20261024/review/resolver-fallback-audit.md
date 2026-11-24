# RTLD_LOCAL cuBLAS 原函数查找修复审计

2026-10-24；独立只读审计。未修改 root 工作树、启动 daemon、执行 GPU 或载入测试库。

## 观察到的失败

`diagnostics/20261024-020229-131667-gemm_probe-nixie` 保存的首次探针真实失败：PID 522866 的 `cublasSgemm_v2` 已绑定到 `libnixiesidecar.so`，但 sidecar `RTLD_NEXT` 原函数地址为零，记录 `original_symbol_missing` 并返回 cuBLAS 状态 1；没有成功 cuBLAS enter/exit。该结果证明“应用 → 包装器”边界已生效，原库转发尚未成功，不能算正确性通过。

诊断中的 `torch-cuda-bindings.log` 显示应用、sidecar、libcublas、libcublasLt 同处 namespace `[0]`。本地 ELF 只读查询确认两库 SONAME 分别为 `libcublas.so.12`、`libcublasLt.so.12`；六个计算入口是普通 `FUNC GLOBAL DEFAULT` 符号，其默认 GNU symbol version 对应各自 SONAME。由这些观察和加载器规则推断，本次 `RTLD_NEXT` 不可见与 PyTorch 的局部加载范围一致，不能推断 cuBLAS 中不存在该函数。

## 建议路径及其条件

先尝试 `RTLD_NEXT`；未找到或归属不符时，仅对两个固定 SONAME 使用 `dlopen(soname, RTLD_NOW | RTLD_NOLOAD)`，再以返回的 handle 查找精确 allowlist symbol，符合本轮有界修复目标。NOLOAD 仅查找已驻留对象；它不自动将 LOCAL 库变为 GLOBAL。同一 namespace 内重新取得 handle 可以查询该对象及依赖的符号，成功 handle 引用必须保持到进程结束，避免缓存地址失效。[Linux dlopen](https://man7.org/linux/man-pages/man3/dlopen.3.html)；[Linux dlsym](https://man7.org/linux/man-pages/man3/dlsym.3.html)

必须满足以下实现条件：

1. **固定库、固定符号**：`cublasLt*` helper/compute 从 `libcublasLt.so.12` 解析；其他本轮 classic helper/compute 从 `libcublas.so.12` 解析。不能扫描任意磁盘库或退化为不带 NOLOAD 的 dlopen，也不能改变 `LD_LIBRARY_PATH`。
2. **两条路径都验证地址归属**：对 RTLD_NEXT 成功和 handle 查询成功都执行 dladdr；指针不能等于本包装器，所属 basename 必须精确为目标 SONAME，或严格合法的同大版本点分数字后缀。不能使用宽松的 `contains("cublas")` / `starts_with("libcublas.so.12")`（后者会误收 `.120`）。建议同时记录规范路径及对应已封存 DSO hash；仅 basename 不提供二进制身份保证。[Linux dladdr](https://man7.org/linux/man-pages/man3/dladdr.3.html)
3. **保留引用**：每个目标库至多保存一个成功 NOLOAD handle，进程内不 dlclose。不得保留函数指针后马上关闭 handle。缺库和缺符号均 fail-closed，记录清楚原因；缺库时不得自行加载另一版本。
4. **不扩大加载器范围**：不加 `RTLD_GLOBAL`、`RTLD_DEEPBIND`，不新建 namespace，不全局替换 dlsym / dlvsym / cuGetProcAddress。其他 namespace、同 SONAME 的多份并存、静态库仍不支持。
5. **精确错误证据**：每次查找前清理 dlerror，之后立即获取并复制错误字符串；记录 `resolver_method`（RTLD_NEXT / NOLOAD_HANDLE）、NOLOAD soname、forward_path/address、dlerror。不能把所有失败都记为无区分的 original_symbol_missing。
6. **保留 ABI 和同步 gate**：此更改只修正原函数定位，不能绕过 coverage flag、owner thread、primary context、capture / pointer mode / descriptor 门禁，也不能改变 allocator 拒绝或 lease 生命周期。

`RTLD_NOW` 可能使此前 LAZY 的对象完成尚未进行的符号解析，因而它并非对加载器状态绝对无影响；在固定依赖的本轮环境可接受，但应保存修复后的 bindings，确认仍由 sidecar 接住预期入口。重新获取既有对象不会重新执行其初始化构造流程；不要用此特性宣称所有第三方库重入都安全。[Linux dlopen](https://man7.org/linux/man-pages/man3/dlopen.3.html)

## 验收所需证据

- 保留本次失败，新的成功实验放入新目录，不覆写旧日志。
- 修复后的六个实际使用入口应具有非零真实地址、正确 DSO 路径、成对 enter/exit、primary context 验证和正确数值输出；仅 bindings 指向 sidecar 不够。
- 无 coverage flag 及其他负向模式仍须在真实调用前拒绝；fallback 成功本身不得改变拒绝行为。
- 多次 GEMM 不应反复 dlopen、反复增加引用；解析事件每个符号有限次数。
- ordinary passthrough 与 Hybrid 分别检验；前者成功不能证明后者的暂停同步安全。

状态：**接受该设计方向，有条件通过静态审计；是否运行通过由新实验结果决定。**
