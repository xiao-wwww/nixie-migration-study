# SHM 数据生产、发布与消费的独立证据检查

本检查器只在CPU上读取日志，不改Rust、不启动GPU任务或daemon，也不改旧run报告。它与数值、迁移安全、退出同步检查分开；通过本检查不能替代全状态结果比较。

入口：`scripts/validate_backend_order.py TRACE --output NEW_JSON`。输出 `PASS_ORDERED_EVIDENCE` / `UNMEASURED` / `FAIL`；POSIX退出码分别0/2/1。Windows的WSL包装可能统一显示非零，最终状态以输出JSON为准。

## 严格证据链

新的daemon记录 `shm_reserve`、`shm_ready_publish`、`shm_ready_acquire`，每个含完整PID、device、`idx<generation>`、planned bytes、daemon全局唯一reservation ID及migration cycle ID。ready acquire只在实际GPU/backend消费者成功取得已完成源之后记录，规划器/status查询不产生该事件。

检查器按monotonic时间排序，按 `cycle + 完整buffer身份 + operation start_ns` 配对迁移端点；end的duration必须精确回指start。HostMem耗尽后回退Storage可改变最终destination，此路径明确允许，不错误要求首尾destination相同。

每个reservation须由同cycle、同buffer/size、同producer的成功结束事件完成生产，随后才能publish；消费须先取得该reservation的acquire，之后才能开始真实copy。AlreadyFreed、失败、取消均不能产生成功数据或成功正字节。一个已消费或失效reservation不能授权下一次copy；相同allocation跨多轮会使用新的reservation。仍驻留SHM的已发布reservation可跨cycle继续有效，其历史不会因新epoch而清空。

严格PASS还要求至少一个完整成功consumer路径；只有reservation、成功producer但缺publication、仅已发布resident或只有取消，不能冒充已验证数据传递。输出计数分别给出GPU/HostMem/Storage生产发布和SHM→GPU/backend完整consumer覆盖。

对截断日志、缺历史reserve/publish、缺端点或cycle等，不能隐式假定“初始SHM已经正确”。可用 `--initial-shm` 提供逐reservation、逐buffer、逐字节数、`observed_before_ns`和ready声明作为有界外部假设，但有该假设的结果始终UNMEASURED，不能得到完整链路PASS。

## CPU反例与版本

v1保存于 `scripts-history/backend-order/`，当时22项测试。v2增加覆盖不足门后25项独立CPU测试通过，见 `backend-order-cpu-tests.log` 和 `backend-order-validator-freeze.json`；不能把root构建期间的旧22项输出记成25项。

反例覆盖：消费者提前于publication、没有真实acquire、错误generation/reservation、重复使用旧ready、多周期id复用、重复端点、跨cycle合法驻留、backend填充前先记录start的合法等待、HostMem→Storage fallback、AlreadyFreed/失败伪成功、错误字节、部分日志、有界初始假设及零consumer覆盖。

容量审计代理独立只读复核v2：未发现旧reservation、错误generation或AlreadyFreed可误通过的路径；确认合法fallback以及“已complete但channel通知尚未送达”的实际消费会被正确接受。schema未记录每块物理offset和所有release/OS-dead residual路径，因此检查器不能证明实际页不存在提前复用；不得扩大为完整SHM所有权或DMA安全证明。

v3 保留 v2 源码/tests/freeze 于 `scripts-history/backend-order/`，只增加新 OS-dead no-RPC 取消语义。完整新 terminal checker 必须通过后，精确匹配的未提交取消可没有 start/duration；其字节与成功覆盖始终为零。其它未知/矛盾端点继续 UNMEASURED/FAIL。v3 自身28项，加 terminal/adapter/共享gate等共101项 CPU 检查全部通过，见 `terminal-backend-freeze-20261023-195843.json`。v3 SHA256 为 `6876d6a1f21e761835f468e9ab31ad9e9c4435185a832c8b9d88733ce30fa8ae`，其 terminal dependency hash 同冻结文件记录。

共享 `backend_order_gate.run(folder)` 原样保存 checker report：存在且可解析的 authoritative daemon trace 中真正零 migration/readiness 才允许 NOT_APPLICABLE_NO_MIGRATION；任何取消或 Failure/token 证据不能走零迁移例外。只取消依旧 UNMEASURED，实际复制必须 PASS_ORDERED_EVIDENCE。不以没有日志代替没有迁移。

## 旧W12288失败日志的审计边界

`backend-order-legacy-032531.json` 保留旧run的独立判断：UNMEASURED。该trace有73个start、67个成功end及11次合法HostMem→Storage fallback，但缺reservation/publish/acquire。旧SHM→backend start可能只是获取源之前的探测，旧backend→SHM end也可能晚于ready通知，所以只列 `LEGACY_PATH_ENTERED_BEFORE_PRODUCER_END` 作为可疑路径时序，不将其宣称实际字节已经提前读取或已损坏。

这不改变该run本来的FAIL和源码上的ready竞态结论；新修复必须由新的完整schema日志及数值结果独立通过。旧日志不补造事件、不用新源码追认成功。
