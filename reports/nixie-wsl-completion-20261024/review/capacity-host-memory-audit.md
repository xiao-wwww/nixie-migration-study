# W12288 双训练的主机内存失败归因

2026-10-24；只读审计，未运行 GPU、未改变 worker/运行配置/安全阈值。原始结果仍为 FAIL，不能把安全取消变成正确性通过。机器 MemTotal 7,906,394,112 B；门限 MemAvailable ≥ 1,610,612,736 B，GPU free ≥ 1,073,741,824 B。

## 两轮证据

| 运行目录（capacity-runs/） | SHM 配置 | 最低采样可用 RAM | 最低 RAM 时 Shmem / AnonPages | 最大 HostMem / Disk 状态 |
|---|---:|---:|---:|---:|
| 20261024-025649-560023-hybrid-gate-w12288-s20-n2 | 3 GiB | 1,479,606,272 B | 3,422,666,752 / 2,216,833,024 B | 671,088,640 / 0 B |
| 20261024-025903-553530-hybrid-shm2048-gate-w12288-s20-n2 | 2 GiB | 1,505,112,064 B | 2,346,266,624 / 3,217,907,712 B | 1,342,177,280 / 536,870,912 B |

原始路径位于 `/home/biubiu/nixie-experiments/wsl-completion-20261024`。逐事件时间线、全部采样、来源 SHA256 保存在 `capacity-w12288-host-failures.json`。最低 RAM 采样发生于取消已开始、train0 已成 zombie 的邻近窗口；控制器的触线读数先抛异常，未追加到 controller_resources，独立 sampler 保留了实际低于门限的读数。不要据 controller_resources 的最小值声称未触线。

两轮 train0 已完成第一 Adam 步并持有真实状态，train1 尚在首步初始化，尚无两份完整最终结果。GPU 仍有约 1.9 GiB 余量，触发的是主机门限。将 SHM 减少 1 GiB 后，Shmem 减少约 1.00 GiB、匿名内存增加约 0.93 GiB，最低可用 RAM 只增加约 24 MiB。第二轮已实际进入 HostMem/Disk 后端，但没有完整数值/恢复验证。

## 源码因果与计量边界

`src/daemon/src/runtime/daemon.rs` 的 `HostMemBufferManager::new` 固定传入 **1 GiB extra_burst_size**。`hostmem_buffer.rs::free_blocks_count` 将 base 与 burst 都视作可用空间，而 `capacity()`/状态分母只返回 base。因此 hostmem 配置 256 MiB 并非硬上限；观测到的 1.25 GiB 正好等于 base+burst，不能误判为驱动泄漏。

`store_vectored` 将 SHM 字节复制至 BytesMut 匿名内存，SHM 映射仍存在。磁盘路径由 SHM 的 IoSlice 直接写入普通文件，会使用文件缓存；当前采样没有 daemon 的独立 RSS/PSS，因此不能把所有 AnonPages 变化精确归于单个进程。客户端 RSS 还含相同共享 SHM，禁止把两个 RSS 简单相加作为实际 RAM。Mlocked/Unevictable 为零并不证明 CUDA host registration 没有资源成本；这里没有驱动 pin 逐页证据。

第一个进程初始 CUDA 注册期间 Shmem 增长至配置大小附近，是固定成本。每个 12288×12288 CPU 权重初始化临时占约 576 MiB；时间线显示释放后 RAM 回升。最终触线在 train1 首步及迁移阶段，已晚于第二层 CPU 权重复制。删除 CPU 初始化临时量不能据此保证消除最终峰值；改变初始化顺序/随机生成方式还会改变哈希基准，必须重新校准。`malloc_trim` 不能释放仍活跃的 SHM/HostMem，当前无证据支持把它当修复。

## 可修范围（尚未修改）

1. 可在研究配置中显式控制 burst，默认保留原值；同时报告 base+burst，避免把 CLI base 当安全硬限。关闭 burst 可减少当前第二轮约 1 GiB 后端匿名存储，但增加磁盘流量，是否安全仍须新构建、独立验证与实测。
2. `alloc_n_buffers` 当前用 `free_mem_buffers.len()+allowed_extra_buffer_cnt` 判定，允许复用 free 池时把这些块重复计算为新增额度。若要硬限，应先要求 `n <= limit - (bookkeeping + borrowed)`，再从 free 池复用/有限新增，并 CPU 测试占用及池保留的总预算。只把 burst 改零不足以证明严格上限。
3. 未被本次成功恢复验证覆盖的 Host↔Storage 路径存在独立缺陷：`allocate_empty_buffer` 对每块 `set_len(accumulated_size)`，应按该块长度处理（当前首块长度零，后续可能超过容量）；`return_associated_buffer` 将 borrowed 只减 1 而非块数；`put_back_mem` 用严格 `>`，恰好归还全部借块时会失败。这些需要专门 CPU 字节往返与借块计数测试，不宜在大 GPU 压力下试错。
4. 磁盘状态的字节数是分配槽计量（每槽 MAX_ALLOCATION_SIZE），不等于已迁移有效字节。需 raw storage/protocol 完整审计后才能声明该层正确。

## 当前决策

不盲降 SHM 到 1 GiB，不降低安全线，不调整 WSL 内存/驱动。先测 W10240 边界；W12288 两轮保留为当前后端配置的安全取消结果。此证据证明当前两种配置不满足主机安全约束，**不证明这台 WSL 在任何实现/配置下都不可能完成 W12288**。后续若修复后端预算与恢复路径，应单独新 cohort，保留本失败证据。

每个 W12288 完整 parameter+gradient+Adam 状态为 2,572,419,232 B，两份共 5,144,838,464 B（约 4.79 GiB）。两次独占物理峰值之和 8,210,350,080 B（约 7.65 GiB）是准入压力代理，包含独占过程中不同时间的临时峰值，不能与当时同时活跃的状态总量混称物理超额；失败时 train1 甚至尚未完成全部状态初始化。
