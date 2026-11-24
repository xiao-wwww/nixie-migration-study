# 退出取消的独立证据检查

`validate_terminal_d2h.py` 检查 daemon 明确记录的 OS-dead 取消；这不把 CUDA 失败变成成功同步，不把释放 GPU 容量变成已经复制的数据。原 `validate_shutdown_cancellation.py` 的 code-4 quiescence 专项规则及原 cuBLAS 严格检查保持不变。

精确身份包含 PID、device、allocation generation 和 migration cycle。已提交 RPC 的取消必须由 duration 精确回指唯一 start，并保留 typed Failure 原始 reason/quiescent，或属于明确的 transport-error 分支。OS 死亡观察须发生在失败/提交之后、取消记录之前。未提交 RPC 的取消必须没有 start/duration，但允许在等待 SHM reservation 期间退出，故不错误要求“完全没有 reservation”。

取消端点必须是 false success、0 bytes、相同 planned bytes。被取消 D2H 不能 publish/acquire ready，也不能被后端读取；相应 ProcessExited GPU credit 必须同身份同 cycle 唯一、发生在取消之后、字节一致，且 copy_success=false。H2D 已有输入或仍在途的后端生产者不被误算为该 D2H 数据；其取消同样不能产生成功 GPU copy。

从 **OS-death observation** 起，不允许此 PID 新 GPU RPC、入组、Enable 或后续 sidecar CUDA 事件。任何 PID 的后续 Enable 均须等本 cycle 的唯一 active_workers=0 排空记录；检查涵盖死亡观察与取消记录之间的间隙。所有规则仅证明日志可观测顺序，不能替代进程身份防重用、物理页完整生命周期或任意 CUDA 路径的证明。源码等待期限为 1.2 s，但 schema 未记录 deadline，独立检查不声称已验证精确期限。

`validate_protocol_with_terminal_cancellation` 返回原 protocol 结构，并保留 `strict_report`。只有独立证明的 **未提交 RPC** 取消端点可从 start/end 配对中排除；原始日志不改，已提交取消不排除。原始任务完成事件来源、实际退出码、成功 copy bytes 和正向/反向覆盖仍分别检查。没有原始成功完成或非零退出，不能得到应用 PASS；任务 `complete` 标记不是同步成功的替代证据。

最终冻结为 `terminal-backend-freeze-20261023-195843.json`（UTC 命名），101 项 CPU 测试全部通过。terminal checker SHA256：`a861bb9d95eb9392d57e5ae9e62357d48494ba0500fbc2d0900436a276b56fcc`。反例包含 live failure、错误 generation/identity 的 Success/AlreadyFreed、伪 OS 死亡、错误 duration、取消后 ready/后台读取、死亡到取消之间的 submission/Enable/sidecar、重复 credit、缺 worker drain，以及伪造应用完成事件。两位独立审核者提出的时间界限/原始 Failure 字段/重复 credit 问题均已纳入。

W10240 pilot `035700-991927`：原 source PASS、两任务 exit0；独立 capacity(require_migration, accuracy≥0.8) PASS，backend PASS_ORDERED_EVIDENCE，原 strict protocol PASS。该轮 **没有触发 terminal cancellation 新路径**；这证明普通数据链和应用结果通过，不能声称实际运行已经覆盖死亡取消。失败旧 run `034034-776773` 保持 FAIL，绝不追认。

W12288 gate `035903-841338` 同样通过应用/后端 gate，2,462次成功transfer；HostMem和Storage实际双向流量均已记录，见 `backend-coverage-035903.json`。该轮也没有触发terminal取消。独立全张量迁移覆盖仍INCONCLUSIVE（部分小张量未迁移），与全状态数值哈希一致不能混为同一结论。

## 首次真实死亡取消及 storage adapter 修正

Tuning 第5轮 `040544-476320-quantum-tuning-w10240-s20-n2` 实际触发新路径：PID968722、cycle55，`17<1>` 已提交D2H返回 code4/quiescent=false，约122.574 ms后获得OS死亡观察并作no-copy取消；后续`23<1>`未提交RPC即取消。两者各134,217,728 bytes的ProcessExited token只回收容量，不产生数据ready。cycle55随后记录worker drain，独立terminal/backend/cuBLAS及数值结果通过。这是此具体退出路径的一次真实覆盖，不是所有异常恢复均已证明。

该轮原 `independent-capacity-validation.json` 为FAIL，原因是storage配对adapter尚将合法“未提交取消”要求有start。原始报告和原始日志均保留。新增 `validate_storage_terminal.py` 重新独立验证完整terminal证据及原任务唯一成功完成/实际exit0，仅从storage start/end配对中排除精确的一个no-RPC端点（原event index2434）；已提交取消、全部实际copy和其它错误都保留。`raw_storage_migration_strict` 显式保留原FAIL。

新 `independent-capacity-validation-v2.json` 总体PASS；adjusted storage仍INCONCLUSIVE（部分小张量未全双向迁移，未放宽覆盖要求）。原、新state-attributed transfer bytes均为56,371,445,760，排除取消未增加成功字节或覆盖。mixed validator采用同一adapter，保留`raw_storage_strict`。这是一项有因果依据的schema适配修正，不是从两个报告中择优选择结果。

storage adapter冻结 `storage-terminal-freeze-20261023-200926.json/.log`，87项CPU检查全部通过（新10项反例加原storage/terminal/capacity/mixed检查）。包括真实未配对成功end、真实copy failure、错误generation、存活失败、缺原完成、非零退出和覆盖不足均不能被无RPC例外掩盖。helper SHA256为`f89bc5262c4042d366ac376c2063d3e159ce241ffbb9c408b0a239e254abc869`。
