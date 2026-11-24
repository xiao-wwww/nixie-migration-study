# Hybrid 死亡候选清理：独立源码审查

本审查只读检查 `scheduler.rs` 的局部修改及调用链，没有运行GPU或构建。审查后源码SHA256为 `678fce9970d9389f4456f35d17b48c5c46cd31b151635552df36dfe209307ae1`，修改前为 `63ef4875c84c423daa285878fde62ef786d6f2626f3fdf4ddc43c33b1f867b1f`。before/after快照在 `scripts-history/hybrid-dead-admission/`。Root另报告044351统一构建通过；本文件不把构建通过替代真实候选分支验证。

结论：未发现阻塞性安全问题。`hybrid_candidate_check`首先通过现有保守 `/proc/<pid>/stat` 检查确认死亡或僵尸；读取错误除NotFound外都按存活处理。client缺失本身不构成死亡，live + missing client仍返回InvalidClient。无法取得死亡时间戳也失败，不把未知状态当可继续。

`hybrid_enable`在准入前、await client lookup后、Disable await后分别检查。死亡取消仅删除这个PID的active成员、pending reservation和调度队列项，不提交Enable，不授予CUDA quiescence、DMA或data-ready。`retire_dead_hybrid_candidate`首先调用`release_member`的`ready()`，failed或stopping group因此仍失败，不清除原错误来恢复运行；其他成员/pending保留。取消后代表成员重新计算，只有active组空时清cooldown。migration分支到此已完成`run_checked`及drain，并释放共同list写锁，没有在后台copy未排空时直接释放其数据池。

检查到原`handle_hybrid_request`还有restore残留检查；死PID在该处保守失败是剩余可用性边界，不能据本修复声称所有退出竞态可恢复。最后一次死亡检查之后仍可能发生进程退出；Enable RPC不确定结果继续原有保守commit/Disable/fail-closed路径，当前修改没有吞掉该错误。已有Disable失败等待OSdeath的语义未由本补丁扩大；cuBLAS与数值独立验证也未改变。

新增五项CPU反例覆盖：live缺client必须失败、dead含stale client可识别、只清目标PID且保留其他成员/pending、failed group不可恢复、stopping group不可恢复。后两者同时要求pending不变。这里未增加完整异步RPC集成测试，真实后续pilot及独立日志检查仍需要确认新事件与结果，旧043343失败记录必须保留。
