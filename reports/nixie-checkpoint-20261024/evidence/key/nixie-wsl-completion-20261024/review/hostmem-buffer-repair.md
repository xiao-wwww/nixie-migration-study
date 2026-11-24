# HostMem 块长度、所有权计额与 burst 预算修复审计

本轮 HostMem/Storage 局部修复已通过统一 CPU 测试和 release 构建；后续合并 readiness 与退出修复后的 W12288 门控 `035903-841338` 已完成真实多层迁移并通过数值和独立顺序检查。容量收益和性能仍以独立实验比较为准。此前失败运行与已有源码快照保持原样，不能用修复代码追认旧结果。

## 已查明的缺陷

| 位置 | 原行为 | 影响 | 修复 |
|---|---|---|---|
| `HostMemBufferInner::alloc_n_buffers` | 将 free 池长度再次加到剩余额度 | 可复用块被重复计入容量，base+burst 硬限失效 | 按 `limit - (stored + borrowed)` 准入，再复用池中块 |
| `allocate_empty_buffer` | 每块 unsafe `set_len(accumulated_size)` | 第一块长度为零，第三块可超过 2 MiB 容量；未初始化字节被假定为有效内容 | 每块 clear 后 `resize(min(remaining, 2 MiB), 0)`，取消不安全 set_len |
| `return_associated_buffer` | 多块借用只减 1 | borrowed 数量永久高估，可导致后续错误耗尽 | 精确减去本次归还块数，并检查总字节数 |
| `put_back_mem` | 断言 borrowed 严格大于返回块数 | 归还全部借用块时 panic | 改为大于或等于，按实际数量扣减 |
| `store_vectored` / `load_to_vectored` | 默认 IoSlice 边界等于 2 MiB 块边界 | 合法分片可 panic；大单片可扩容超过记账单位 | 按连续字节打包/散布，支持空片、跨块及尾部短块 |
| 重复 BufferId | 新值加入后不扣旧块数量 | stored 计数高估 | 替换时扣除旧值数量；峰值包含替换前暂存的新块 |

`store` 和 `store_vectored` 现在要求输入总字节数与 BufferId.size 一致且非零。load 在删除唯一存储副本前检查目的容量与已存各块长度。短目标或不匹配输入返回错误并保留已有副本。

## 可审计的主机内存预算

daemon 读取 `NIXIE_HOSTMEM_BURST_MIB`：缺省保持历史 1024 MiB；显式值允许 0 到 4096 MiB 的偶数十进制整数。空串、负数、带符号值、单位后缀、奇数、越界和溢出均拒绝。解析发生在创建 SHM 之前。研究可显式设为 0 或 256，避免把额外 1 GiB 当作 `--hostmem` 的一部分而漏报。

启动日志及 `hostmem_budget` 事件报告 base、burst、effective 三个容量，`nixie status` 分母改为 effective。内部 `.capacity()` 仍返回 base，以保留既有预取策略的语义。

`hostmem_peak` 记录管理器 2 MiB 块额度的 active、pending、retained、peak_active 和 peak_retained。pending 包含已分配但尚未写入 map/borrowed 计数的新块，覆盖同 ID 替换的短暂双份所有权。retained 包含空闲缓存；归还超出 base 缓存数的块直接释放。该事件是块所有权计量，不是进程 RSS、allocator 实际页回收、页缓存、SHM 或整个 WSL 内存上限；操作系统的主机内存安全门限仍必须保留。

## CPU 验证范围

新增 8 个 HostMem Rust 测试直接操作真实 BytesMut 和 StorageBufferManager：

- 1 字节、1/2/3 个整块以及 3 块加 73 字节的初始化长度、全零可读内容、全部借出归还。
- 已预分配或释放回池的块不能重复增加额度；零 burst 的 2 块预算拒绝第 3 块。
- 显式 burst 是唯一额外额度；归还后仅保留 base 数量的缓存。
- 多个空片、跨 2 MiB 边界、大输入片、短尾块与不同输出片形状的逐字节一致性；额外输出尾部保持原值。
- 不匹配输入和短输出不删除已有副本。
- 同 ID 替换的存量计额与暂存峰值。
- 真实临时磁盘文件：HostMem → Storage → HostMem → 字节输出，覆盖 1/2/3 整块及最后短块；每个阶段检查 stored/borrowed/free 所有权。
- 清理一个进程时保留其他进程的数据和在途借用计额。

另有 2 个 daemon 预算解析测试，验证默认、合法值和全部非法值类别。新增 Storage 局部修复后另有 3 个真实文件故障测试，共 13 个新 CPU 测试。测试不接触 GPU，也不创建 Nixie daemon，已由根代理串行执行并通过。

后续验证：统一构建 `20261024-032400-656410` 成功，migration CPU suite 24/24 通过，预算解析测试另由根代理执行并封存。W10240 HostMem-fix gate `20261024-032458-526733-hybrid-hostfix-gate-w10240-s20-n2` 通过；W12288 gate `20261024-032531-013599-hybrid-hostfix-gate-w12288-s20-n2` 暴露另一条 SHM readiness 顺序缺陷并保持 FAIL，不能据较小负载通过推断容量收益。修复及后续验证见 `backend-readiness-repair.md`。

## Storage 局部失败提交修复及剩余边界

只读审计发现 `StorageBufferManager::load_to_vectored` 在读取成功前删除 disk_bookkeeping。经根代理明确扩大到该局部错误路径，现已改为：在同一 mutex 内保留源元数据并执行 IO，仅完整成功后才删除 key 并将 extent 归还池；失败返回不消费来源。磁盘写入错误也会将未发布的 extent 归还池，文件扩容失败不再推进 file_size。

3 个 CPU 负例使用真实临时文件：读取前截断至 0/37 字节，检查 Err、来源可查询且 extent 未被释放，然后显式恢复测试数据才验证成功重读；将 fd 换成只读以触发写失败，检查同一未发布 extent 可再次使用且其他 key 不变；只读 fd 的 set_len 失败不推进分配器。该补丁不声称能恢复被外部截断的数据，元数据保留只表示保留可追踪来源与禁止错误复用。

HostMem ↔ Storage blocking IO 仍用 panic 传播错误，临时借用 Vec 被丢弃后 borrowed_count 不能自动恢复。这是保守额度泄漏/无法恢复，未发现此路径能把仍被使用的块提前归还并继续成功 DMA。跨 execution 的 RAII 恢复只写设计审计，未合并。任何 IO 错误仍应判实验失败，不能把请求完成或进程退出当作拷贝成功。完整边界见 `storage-failure-boundary-review.md`。

## 变更边界

本轮只修改 `src/daemon/src/runtime/migration/hostmem_buffer.rs`、`src/daemon/src/runtime/migration/storage_buffer.rs` 和 `src/daemon/src/runtime/daemon.rs`，保留其他已验证的退出同步、迁移、cuBLAS 及调度改动。作者没有运行 GPU、启停 daemon 或构建二进制。容量代理对本补丁进行独立只读审查；审查及根代理的构建测试结果应与本文一起归档。
