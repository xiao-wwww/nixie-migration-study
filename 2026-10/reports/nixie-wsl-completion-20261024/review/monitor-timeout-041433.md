# 041433 资源查询超时：原 FAIL 保留，监控方案未改动

`20261024-041433-163532-temporal-tuned-w12288-s41-n2` 因控制器的独立 GPU 空闲内存查询在 3 秒内没有返回而安全中止。原始错误为 `subprocess.TimeoutExpired`，不是 Rust 迁移异常；该轮原结果仍为 FAIL、任务记录明确收到 controller cancellation，不能用之后取得的正常样本改判成功。

正式监控、runner、Rust、daemon 配置均未因本诊断改动。GPU 空闲至少 1 GiB、WSL MemAvailable 至少 1536 MiB、原 3 秒查询上限保持。根代理决定先用冻结配置完成剩余正式点，仅对本次基础设施中止安排一次预先注明的附加复验；原 FAIL 计入总分母和失败率，复验独立保存。若再次发生未知超时，再暂停并单独建立新监控 cohort，禁止无限重试。

## 实际证据

- 独立 sampler 共 87 次 GPU CLI 查询全部成功，最慢 246.832 ms；它和控制器使用不同查询参数、不同进程，成功不能替代控制器当时缺失的结果。
- sampler 第 77 次 GPU 查询开始于 290450106112986、结束于 290450166503683，耗时 60.386 ms，GPU free=2325 MiB，MemAvailable≈3063 MiB。
- 依据 stop 文件 mtime 和该 sample 的 wall/monotonic 偏移估算，查询完成在控制器 stop 之前约 191.798 ms。但 sampler 在所有查询及进程信息读取完毕后才统一写文件；`000077_gpu.json` 的实际 mtime 在 stop 之后约 **479.991 ms**。因此不能认定这条 fresh 数据在作出中止决定时已经可供控制器读取。
- sampler 第 75、76 次的 Nixie status 与 status-process 查询均达到各自 2 秒 timeout。第 76 次整体耗时 4.056 秒，随后才开始第 77 次。全轮最大 sample-start 间隔为 4.118 秒；不能通过事后挑选最新成功值抹去间隔中的未知状态。
- sampler 最低 GPU free=2015363072 bytes（1922 MiB），最低 MemAvailable=2677997568 bytes（约 2553.94 MiB），均高于既定门限；控制器已记录的最低 MemAvailable=2662318080 bytes 也高于门限。它们是离散样本，不是未采样间隙中的连续资源证明。
- 历史数据没有 system CPU utilization、load 或 CPU PSI，不能归因为 CPU 饱和。部分进程状态为 D（disk sleep）、major fault 累计增加，表明存在等待/页面活动，但不足以证明 GPU 查询超时的唯一原因。没有用当前系统状态替代故障时历史证据。

逐条时间、查询结果、原始错误、门限、原始文件 SHA-256 与 mtime、73–81 号 sample 见 `analysis/monitor-timeout-041433.json`。提取是只读描述性分析，不改变任何 gate verdict。

## 后续独立监控设计（仅建议，未实施）

若该故障再次出现，再将安全 GPU/RAM 采样与较慢的 Nixie 状态采样分开。独立进程只做 GPU0 内存与 `/proc/meminfo`，按原节奏输出完整样本并原子发布最新记录；丰富的 Nixie status sampler 保持独立证据用途。控制器不把 Nixie 管理预算或进程登记量当成物理 GPU free。

接受样本必须同时满足：同一 run/monitor 身份、唯一 GPU0、成功返回码、无超时、字段完整且有限非负、时间序列单调、query-start 的保守年龄不超过 3 秒、完整发布已发生。query-end 仅用于描述耗时，不能将很早开始但晚返回的查询伪装成新鲜样本。GPU 或 RAM 低于原门限立即失败；未知/过期/进程退出/损坏数据/超过 3 秒的采样连续性缺口要锁存失败，后来的新鲜值不得清除已经超窗的未知历史。

还需明确控制器自身阻塞时的独立 watchdog 行为；仅靠控制器下一次轮询检查不能承诺绝对墙钟 3 秒内响应。任何专门停止控制器的机制须精确验证所属 PID/启动时间并记录原因，不能误停其他用户进程。在这一机制和测试定义完成前，不把设计称为已验证安全监控。

建议 CPU 测试覆盖：新鲜正常样本、恰好门限及低于门限、3 秒边界、旧 start/新 end、future timestamp、错误 GPU、其他 run、部分 JSON/原子发布、供应者超时和进程死亡、连续性缺口后恢复仍锁存失败、控制器暂停时 watchdog 的行为。可用 fake clock/provider 与 CPU-only 子进程验证；不得通过拉长 timeout、忽略未知或回填样本使测试通过。
