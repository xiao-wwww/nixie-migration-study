# HostMem / Storage 补丁独立复核

2026-10-24。复核对象为当前 `src/daemon/src/runtime/migration/{hostmem_buffer,storage_buffer}.rs` 与 `src/daemon/src/runtime/daemon.rs` 差异。本人只读审查，没有执行 Rust build 或 GPU；统一 CPU tests/build 由主任务执行。此前 W12288 两轮失败文件与定量归因报告保持原样。

未发现阻塞本补丁进入统一测试的实现问题。

- HostMem 空块改为按各块有效长度初始化；多块 borrowed 计数、恰好全部归还、free池重复容量额度均已修复。store/load 的 IoSlice 边界与物理块边界解耦，空片、跨块及末尾短片处理合理；短目标在删除唯一源前被拒绝。
- 峰值事件纳入尚未入表的 pending 块，可记录同 key 替换期间旧值+新临时值的额度。指标是 2MiB 管理器块容量，不能解释为操作系统实际 RSS。
- burst 默认为原先1GiB，显式值要求0..4096范围内偶数MiB，非法配置拒绝；状态总量改为base+burst，启动事件保留两部分。CPU负例涵盖格式与范围。
- Storage 完整读取成功后才移除源 metadata 并回收 extent；截断/短读保留源 key 与占有状态。新目标写入失败只回收未发布 extent，扩容成功后才更新 file_size。实际文件负例分别覆盖截断、只读FD写入失败及扩容失败；截断后显式恢复fixture再重读，不假称原数据未损坏。
- HostMem 测试包括真实 Storage 多块/末尾短块往返、free池拒绝、explicit burst、进程清理保留其他PID及借用块，覆盖所修边界。

仍保留范围限制：单次 short read/write 返回失败而非自动重试；execution 级异步失败或 panic 的借块RAII恢复未在本补丁完成；公开Storage API的sum/BufferId长度强校验、较大目标切片断言和同key成功替换旧extent回收属于原有未覆盖边界。当前固定BufferId与精确slice迁移调用未显示这些触发，不能据本次局部修复宣称完整磁盘故障恢复协议。

主机收益必须经新构建、独立字节/协议验证和安全门实测后报告；源码与CPU测试审查通过不能自动把旧W12288失败改为成功。
