# 完成后的 quiesce 失败：独立取证与受限核验

对象：`real-app-runs/20261024-021317-864422-nixie-seed20-pressure100`。原 `results.json` 的 `FAIL` 与原日志完整保留。本次只添加取证报告、可选核验器与 CPU 测试，未改 runtime、未操作 GPU 或 daemon。

LLM PID 569353 的关键原始时间：

| 事件 | monotonic_ns |
|---|---:|
| 最后一次 cuBLAS 返回 | 283130823674155 |
| 应用 success complete，24 请求完成 | 283130824288906 |
| seq66 quiesce 成功结束 | 283130885765633 |
| 该 PID 最后一次迁移结束 | 283130890129333 |
| epoch138 daemon Stop | 283131203597815 |
| seq67 quiesce begin，in-flight=0 | 283131204615942 |
| seq67 quiesce end，in-flight=0、sync_success=false | 283131204629166 |
| epoch139 ACK，明确 os_confirmed_dead_pids=[569353] | 283131283061736 |

失败同步在应用完成后约 380 ms；daemon 在其后约 78 ms 明确确认该 PID 已退出。三任务真实退出码均为 0。失败后未记录该 PID 的 cuBLAS 提交/返回、Enable、admission 或迁移事件。现有完整协议检查独立 PASS，包含 1 次 OS-dead ACK；严格调用检查的唯一错误是把这次终止阶段失败的同步也要求为成功。

这些事实支持“终止阶段尝试失败，但随后按 OS 确认退出路径移除进程”，不支持把失败同步改写为成功。原始 quiesce 事件没有具体 CUDA 错误码，所以不能据此断言某个具体驱动错误或确切 context teardown 根因。

新增 `scripts/validate_cublas_completion.py::validate_with_completion_exceptions(folder, exit_codes_by_pid=None, log_names=None)`：控制器可在写 `results.json` 前传入已观察的 PID→退出码；离线取证可读取既有结果。函数保留全部 strict 顶层指标并嵌入 `strict_report`，只按原始日志位置匹配允许分类的错误。

例外必须同时满足：唯一失败尝试；实际 success complete 早于失败 begin；begin/end 都为零 lease；实际退出码 0；无完成后 cuBLAS 调用；无失败后该 PID 的权限、admission、迁移或再次 quiesce；匹配当前 Stop token 的唯一后续 ACK 明确该 PID 为 OS-confirmed-dead。任何缺项或其它严格核验错误都会保持 FAIL。失败同步仍为 false，不能作为 DMA 授权；完整协议与数值/状态核验仍必须另外通过。

13 项 CPU 对抗测试通过，包括工作期间失败、非零退出、无 OS-dead 证据、ACK 过早、后续提交/Enable/DMA、非零 lease、多次失败、其它原有严格错误不被吞掉，以及成功 ACK 缺失。包装器默认 `require_quiescence=True` 并传给严格核验；即使终止例外成立，零成功 ACK 仍保持 FAIL。首次真实取证得到 `PASS_WITH_PROVEN_POST_COMPLETION_OS_DEATH`，新增 `cublas-completion-forensic-validation.json`；嵌套 strict 状态仍是 `FAIL`。首次报告生成时已有大量成功 ACK，之后的一致性修正不改变它的取证结论，未覆盖原报告。

同一轮的 storage 独立报告 `application-storage-validation-forensic.json` 为 PASS：LLM 76/76 参数 storage、训练 6/6 参数与 12/12 CUDA Adam storage 全部有有效生命周期内的完整双向覆盖，240 次迁移操作可归因这些真实状态。此结论独立于终止阶段例外，不扩展到未记录的 KV cache、梯度、buffer 或 CPU optimizer state。
