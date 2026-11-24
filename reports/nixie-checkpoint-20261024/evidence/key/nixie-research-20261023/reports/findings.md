# 本轮执行结果（2026-10-23，Asia/Shanghai）

真正推进到可核对的GPU→SHM→HostMem→SHM→GPU迁移和数据恢复闭环。该结果来自默认关闭的显式诊断入口；原版自动压力迁移、Temporal Multiplexing性能、三项优化研究仍未完成。

共53组运行，51PASS、2FAIL，全部保留；62条任务汇总；1136条可配对的实际成功buffer迁移操作。13组正向迁移含6组全驻留往返（few-large/many-small各3轮）。所有正向诊断四方向都有精确bytes与单调时钟，恢复后完整校验通过。

| 阶段 | 本轮判定 |
| --- | --- |
| Gate0 | PASS：Native/A/B/A+B正确性及退出码 |
| Gate1 | 框架可用：原始日志、CSV/JSONL、时钟、开销pilot；设备时间线/生命周期待补 |
| Gate2 | 安全扫描完成，g:语义已实测；全局驻留压力与OSR未建立 |
| Gate3 | 诊断触发的四向迁移/完整数据PASS；原版自动迁移UNVERIFIED |
| Gate4 | 正式性能基线未建立 |
| Research A/B/C | A仅trace pilot；未宣称优化实现或收益 |


代码：保留原有open variadic和WSL NVML路径补丁；新增SHM CString/errno修复、4项SHM生命周期测试；空迁移提前返回及1项覆盖所有方向的单测；显式env门控的有界诊断迁移/恢复；opt-in逐buffer事件与错误可见性。共6个仓库文件有diff，详见env/final/git-diff.log（可直接git apply的patch文本）。诊断仅接受inactive目标、限定请求及实际整块选择<=256MiB、显式Disable同步和容量检查，恢复不完整时拒绝Enable。

构建和检查：最终Release build --locked -j2退出0；SHM4/4、空迁移1/1、open Native及sidecar拦截各9项通过（拦截provider明确是libnixiesidecar.so）；解析器纯测试、默认GPU源拒绝、零/超额/错误目的地防护均通过。一次新增代码编译失败101已修复且日志保留。编译保留2项可见性警告；未安装rustfmt或其他依赖。

失败运行：

| run_id | exit codes | 记录 |
| --- | --- | --- |
| 20261023-020044-607905-P-768-nixie-single | [-15] | Workload ready timeout |
| 20261023-020952-427918-cap96-WSS128-budget-rejection | [1] | Task exited before ready barrier |


第一项是旧构建的真实挂起，已记录并在修补后回归；第二项是预期逻辑预算拒绝，不是物理OOM。原先PYcat SyntaxError仅作为历史损坏脚本证据，不计为本轮Nixie失败。两个任务均可能输出缺少NumPy的非致命警告；本实验无NumPy依赖，未安装依赖。

原始材料在runs/、builds/、tests/、env/、daemons/。reports/results.csv、oversubscription_matrix.csv、sampling_overhead.csv、migration_metrics.csv和migration_phase_summary.csv可直接分析。所有wall/monotonic字段分开；缺失信息留空/null，未用人类可读四舍五入字节伪造精确值。

最终恢复daemon PID 105819，128m/256m/g:0.5/auto-prefetch=false，诊断和事件开关关闭，0个注册任务，SHM128MiB。未改驱动、未安装系统依赖、未连接共享服务器。全部采样中GPU物理free最低3.775GiB、WSL MemAvailable最低4.887GiB；这是离散采样下界观测，不保证瞬时最低值。

下一轮具体任务：补一个真正的aggregate residency budget/admission实验原型，与现有per-process allocation cap分开，使有限128–256MiB工作集能够自动触发原版搬运；先证明自动evict/restore正确性，再建立固定工作量的切换/迁移性能基线。详细边界见outstanding_issues.md。
