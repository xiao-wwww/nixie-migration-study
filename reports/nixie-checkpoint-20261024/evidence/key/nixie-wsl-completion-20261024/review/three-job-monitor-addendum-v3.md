# 三作业独立 pilot：监控补遗 v3

本补遗只增加显式监控供应者选择，不改变原 `capacity-three-job-pilot-design.json` 的字节、工作量、顺序、GPU/RAM/磁盘门限或任何 deadline。原设计 SHA256 为 `1e9287d059964c7b70e841a644e4986aaae093886a416972aea9f990b8036c4d`。原 CLI、V1 和 V2 组必须独立保留，不能把不同监控/构建的耗时混池。

独立 runner 现接受 `--execute --monitor direct-nvml` 或 `--execute --monitor persistent-nvml`。前者映射 `monitor_cohort.py` / `nvml_memory_probe.py`，后者映射 `monitor_cohort_v2.py` / `nvml_persistent_probe.py`，V2仍记录其V1 helper依赖。没有显式 provider 会在任何准备/执行前拒绝；选择模块本身不创建探测进程。`--prepare-only`只读三份 Native solo 真值并做CPU校验，不查询GPU。

实际三job只允许 root 在匹配最终源码/构建的V2 W12288高点先决关口PASS后串行启动。若该最后关口不能成立，三job记为 `BLOCKED_MONITOR_PRECONDITION`，不运行其高压力任务。此CPU补遗、代码准备和测试本身不是先决关口PASS，也不是三job实测结果。旧V1接口保留用于清楚追溯，不授权再次高压试探。

实际关口更新：050624最终V2高点source FAIL，原因combined_query_stale；backend顺序PASS未推翻该失败。Root据预定规则停止高压力升级，三job现为 `BLOCKED_MONITOR_PRECONDITION` 且零GPU任务执行。以下代码接口保留用于可复核的已准备方案，不继续启动本轮三job。这个限制是现有WSL环境监控可靠性不足，不能写成单纯“等待5090”。

运行前 `prepared.json` 固化两套monitor源码与依赖、runner、原worker、独立checker、构建身份。每一stage内再次核对源码/构建不变，建立独立provider context并要求返回identity与系列起始完全相同。原文件不修改；运行中新写 `monitor-addendum.json`、per-run `monitor-identity.json` 和原始 `monitor-queries.jsonl`，完整复制查询证据到对应run。最后恢复普通daemon，无同cohort retry。

V2用预初始化独立进程减少初始化开销，但每次仍要新的序号/新查询结果，控制最大unknown窗口仍3s，GPU1GiB/RAM1536MiB门限不变；磁盘真实backing filesystem与启动12GiB/期间2GiB额外门限不变。源case、worker和观测sampler均未编辑。三job共存证据仍要求全部首步状态ready后、第一次continue之前存在严格正交集；不把注册数或sum solo peaks当实际状态驻留。

轻量CPU测试共27项通过（runner13、aggregate7、index7），日志 `three-job-runner-cpu-v3.log`。包括显式provider映射、选择时不进入probe、双provider依赖固定、原设计hash不变，以及原安全/失败即停止/恢复/拒绝/monitor隔离反例。最终运行仍按实际helper与integration hash识别；测试不是监控压力验证。
