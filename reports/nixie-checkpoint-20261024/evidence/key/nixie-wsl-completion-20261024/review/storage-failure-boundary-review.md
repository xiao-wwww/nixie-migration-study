# Storage 与 HostMem 失败路径：提交边界与残余风险

范围为 2026-10-24 WSL 实验候选源码，旧运行与旧构建不修改。本次在根代理明确授权后，仅修改 StorageBufferManager 的局部来源/extent 提交，不改变调度协议或跨进程消息。

## 已修改的局部事务

读取时，在 manager mutex 内查询并 clone AllocationInfo，持有同一锁完成现有 vectored read。完整读取返回 Ok 后才删除 disk_bookkeeping 并把 extent 放入 free 池。如果 seek/read 失败或字节数不足，错误向外传播，元数据和 extent 的所有权留在 map。任何失败不生成成功返回。

写入时，先保留一个尚未发布的 extent。若复用空闲 extent，任何 seek/write/短写错误都将它放回池；若扩展文件，仅 set_len 成功后提交 file_size，之后的 IO 错误也归还这段未发布 extent。池中残留的部分字节没有任何已发布 key，后续重写它不会覆盖已存在来源。不为错误写入创建 disk_bookkeeping。

保留原有完整成功时的返回和消费语义，不自动重试部分 IO。源/目的外部文件被修改仍属于错误；元数据留存不保证文件字节未损坏，更不保证重试一定成功。

## 真实文件负例

`runtime::migration::storage_buffer::tests` 的 3 项测试无需 GPU：

1. 成功写入后从外部截断文件至 0 或 37 字节。load 返回 IO 错误，contains/dump 仍能查询来源，地址不变、free 池为空。测试显式重写原 payload 后，完整重读逐字节相等，才删除 key 并归还 extent 一次。
2. 先写两个 key，释放其中一个形成 free extent，再把 manager 的 fd 换为只读。写入释放 key 失败，没有新 key，free extent 地址保留、另一个 key 仍存在。重新打开可写 fd 后可复用同一个 extent，原活动 key 的数据保持一致。
3. 空文件 manager 改为只读 fd。set_len 失败，file_size 仍为 0、无 key、无额外 free extent，真实文件长度仍为 0。

这些测试待根代理统一执行；此文创建时不把测试代码存在等同于测试通过。

## 本轮未修改的跨 execution 错误恢复

`hostmem_to_storage_transfer` 先 pop HostMem 数据转为 borrowed，再在 blocking worker 内 store。IO 错误由 panic 宏上报并令迁移失败，局部 Vec 会被释放，但 manager 的 borrowed_count 不会自动扣减，而且原 HostMem key 已被移出。该路径会丢失恢复所需的可查询来源并保守耗尽额度，尚未实现透明重试。

`storage_to_hostmem_transfer` 先 allocate_empty_buffer 计入 borrowed，再读磁盘。失败后本轮 Storage 源 key 仍保留，但 worker 退出时临时 Vec 被释放，borrowed_count 仍可能泄漏。没有把半读数据注册成 HostMem 成功副本。

这些错误仍经 MigrationAudit 变为失败并排空已追踪的 worker，不能被忽略后继续将目标数据视为正确。本轮未改 execution、未新增成功授权，也未证明完整 IO 故障恢复可用。

可单独评审的后续方案是借用 RAII guard：出 HostMem 的 guard 持有 BufferId 和原块，在写入失败/异常时将其恢复到原 map，成功才归还空闲池；入 HostMem 的 guard 在失败时归还空白/部分写入块而不关联 key，完整读取且关联成功后提交。但它必须评审阻塞任务取消、mutex poison、进程同时退出、重复 key 以及 Drop 不得 panic 等边界，不能仅在 await 之后补一个 decrement。这一方案未实施。

## 其他既有接口限制

- Storage 的读接口外层接受总目标长度大于等于请求，内层仍断言恰好相等；当前生产调用给出精确长度。任意过长目标的 API 行为仍待单独清理。
- store 仍使用一次 vectored write；合法部分 IO 会保守返回错误，未实现推进 IoSlice 后重试。
- store 的总长度与 BufferId.size 未作完整一致性检查，同 key 替换也未回收旧 extent；当前正常迁移调用使用匹配、唯一来源。成功 roundtrip 不能外推为所有异常调用安全。
- 未做真实 GPU DMA 期间磁盘故障注入；CPU 文件负例只证明 Storage 管理器的局部错误返回/所有权边界。

因此后续容量实验只有完整数值、迁移与错误检查全部通过，才可计为容量收益证据。任何磁盘异常、panic 或主机内存安全门限触发仍保留为失败运行。
