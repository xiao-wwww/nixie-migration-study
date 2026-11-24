import json
import launcher as h
s=json.loads((h.ROOT/'analysis/summary.json').read_text())
a=json.loads((h.ROOT/'analysis/final-evidence-audit.json').read_text())
c=json.loads((h.ROOT/'current-daemon.json').read_text())
rows={x['policy']:x for x in s['comparison_summary']}
t=rows['temporal-fifo'];g=rows['hybrid-fifo'];n=rows['native']
lines=['# Nixie 计划书续作：Research C 受控 Hybrid 原型实测','',
'本阶段完成分组准入、全组暂停及受控预算迁移原型的小规模功能和性能 pilot。设备内核并发关口仍未通过：六份 profiler 导出均缺少 CUDA kernel activity，因此不能将两个运行许可写成 GPU 同时执行，也不能宣称计划书全部完成。','',
'## 运行范围与版本','',
'环境为用户真实 Windows/WSL2 Ubuntu 22.04、biubiu、~/Nixie、RTX 5060 Laptop 7.96 GiB、现有 PyTorch 2.9.1+cu128。未安装依赖、修改驱动、使用 sudo 或逼近物理显存耗尽；只改真实仓库和本阶段 artifacts，未修改 sources/ 同步资料。','',
'全部 35 轮正常工作负载：33 PASS、2 FAIL，失败证据均保留。最终 v3 同一二进制/同一 workload 的 25 轮功能与证据检查全部 PASS；其中 15 轮是每种策略 5 次的正式对照，3 轮是独立插桩 profile cohort。另有 9 个预期拒绝测试（每个版本 3 个），不混入正常成功率或性能；两次原生 CUPTI 诊断也单列。','',
'| Cohort | PASS | FAIL | 含义 |','|---|---:|---:|---|']
for cohort,record in a['cohorts'].items():
    meaning='最终固定版本' if cohort=='hybrid-v3-atomic-evidence' else '修复前证据，排除正式性能统计'
    lines.append(f"| {cohort} | {record['passed']} | {record['failed']} | {meaning} |")
lines += ['',
'最终构建的针对性检查为 18 项证据工具测试、7 项 common、24 项调度、13 项迁移、5 项提交许可，加 1 项 CUDA 错误分类，共 68 项通过。两次早期编译/旧测试输入失败日志均保留在 builds/；没有把零测试输出算成验证。','',
'## 相同预算的正式对照','',
'三任务各 96 MiB、few-large 16 MiB buffer、每任务固定 500 次 ATen elementwise 更新，每轮同步并停留 5 ms，全部 buffer 执行 min/max/float64 checksum。随机种子 39107 固定策略顺序，任务优先级一致；初始化/ready 之后到最后 complete 的 makespan 包含最终完整校验。','',
'时分与 Hybrid 使用同一协议、250 ms 时间片、FIFO、288 MiB 全局 managed-residency 预算，分别最多 1 和 2 个运行许可。Native 未受 Nixie 预算约束，只作参考；不能称为相同显存限额的算法对照。','',
'| 策略 | n | 中位耗时 s（min–max） | 中位迭代/秒 | 全轮迁移 MiB | 主机迭代 P95 ms | 最长提交等待 ms | 完成率 Jain |','|---|---:|---:|---:|---:|---:|---:|---:|']
for policy in ('native','temporal-fifo','hybrid-fifo'):
    r=rows[policy];pause=r['longest_cpu_launch_pause_ms_median']
    pause_text='—' if pause is None else f'{pause:.2f}'
    lines.append(f"| {policy} | {r['n']} | {r['makespan_s_median']:.3f}（{r['makespan_s_min']:.3f}–{r['makespan_s_max']:.3f}） | {r['aggregate_iterations_s_median']:.2f} | {r['total_migration_bytes_median']/h.MIB:.0f} | {r['host_iteration_p95_ms_median']:.3f} | {pause_text} | {r['finite_job_completion_rate_jain_median']:.6f} |")
lines += ['',
f"在本工作负载下，Hybrid 相对同协议时分 makespan 中位数下降 {(1-g['makespan_s_median']/t['makespan_s_median'])*100:.2f}%，全轮实际复制字节中位数下降 {(1-g['total_migration_bytes_median']/t['total_migration_bytes_median'])*100:.2f}%。Hybrid 仍比 Native 参考慢 {(g['makespan_s_median']/n['makespan_s_median']-1)*100:.2f}%。5 次重复仅是本机 pilot，不支持跨应用、跨 GPU 的普遍收益或统计显著性声明。",'',
'表中全轮迁移含初始化和收尾，不能当作仅 go→complete 期间复制量。P95 是主机观察的同步迭代延迟，包含调度等待；有限作业完成率 Jain 不是稳态 SM 份额公平性。Hybrid 的该 Jain 值低于时分，不能宣称全面改善公平性。该负载含 5 ms 停留，结论不能直接推广到持续满负载计算。','',
'## 功能与暂停证据','',
f"最终 cohort 实际完成 {a['positive_migration_operations']} 次正字节 GPU↔SHM buffer 复制，核验 {a['whole_group_stops']} 次全组 Stop、{a['sidecar_sync_acknowledgements']} 次 sidecar 同步确认及 {a['os_dead_acknowledgements']} 次已成功完成任务后的 OS 死亡例外。独立复核逐次配对 start/end，整个复制区间 active set 为空，并检查 donor 属于本代已确认集合。",'',
f"记录到 {len(a['nonzero_host_submission_drains'])} 次非零 host submission lease 开始、最终 in-flight=0 且 CUDA sync 成功的排空。所有任务完整固定工作量与校验通过；最大 coherent admission 不超过对应预算。最低采样物理 GPU 空闲为 {a['minimum_sampled_gpu_free_bytes']/h.MIB:.0f} MiB，远高于 1024 MiB 停止阈值。",'',
'该预算只覆盖大块受管理 VMM handle，包含 PyTorch 预留空间，不覆盖 context、所有小分配或整个物理显存。status 的多进程注册、原子 active group 和实际迁移是不同层次的证据；本轮不是原版 Nixie 的自然物理显存压力实验。GPU↔SHM 是本轮方向，前阶段 HostMem 四方向属于另一个封存 cohort。','',
'## 实际发现与修复','',
'1. v1 第三次 pilot：H2D 数据复制已完成，SHM 后台 worker 对 channel.closed 的循环完成条件和 select guard 两次读取发生竞态，直到 30 秒 deadline 才返回失败。新路径保持暂停而未错误 Enable。已结束该轮两个剩余自有客户端，保留退出 [0,1,1] 和干预记录；修复使用每轮一致快照，新增确定性关闭竞态与 restore-only 空 backend CPU 回归。','2. v2 smoke：三个任务均退出 0、数据正确，但 Python 和 Rust 向同一日志写入时分段交错，损坏一条 quiesce_begin，严格核验正确拒绝该轮。原 FAIL 不改写。v3 将 Python 和 Rust 事件先组成完整记录再写入；最终独立检查无破损 JSON。','3. 迁移失败、worker panic 和不确定 DMA 状态均向调度层传播。未确认 DMA 排空时保留对应资源直至 OS 确认客户端退出；因此 30 秒是取消触发点，不是总返回时限。','',
'## 设备时间线未完成的部分','',
'三组 profile、六份 Chrome trace 均成功导出并通过数据校验，但每份只有 CPU activity，CUDA kernel 数为 0。日志明确报告 CUPTI_ERROR_INVALID_DEVICE (2) 和初始化失败。额外的无 LD_PRELOAD 原生诊断在现有环境与显式现有 CUPTI 库路径两种配置下，cuptiGetVersion 成功（API 26、包 12.8.90），cuptiSubscribe 与 concurrent-kernel activity enable 均返回同一错误 2；库存在且 SHA256 已保存。路径调整没有解决，问题不依赖 Nixie 拦截；底层兼容性原因仍未判明。','',
'这不是已确认的权限错误；没有改驱动、管理员设置或安装其他 CUPTI。即使以后取得活动记录，也仍须建立跨进程时钟校准误差界限后再判定短 kernel 的实际重叠。当前 device_overlap_status 全为 UNMEASURED，不能据此肯定或否定设备并行。','',
'NVIDIA 的 [CUPTI 12.8 发布说明](https://docs.nvidia.com/cupti/12.8.1/release-notes/release-notes.html) 对 Blackwell 新 HW trace 列出 WSL 限制；这只是排查背景，不能据该文直接认定本机错误 2 的根因，也不能推广成所有 WSL tracing 均不支持。','',
'## 使用范围与下一关口','',
'本原型是显式 opt-in，仅限单 GPU、单 host 提交线程、已审核的 allocation/ATen elementwise runtime 路径。cuBLAS/torch.mm、graph/capture、async allocator、第三方和直接 driver launch API 未获得覆盖证明；不支持的已审核入口返回 801。flags-off 双进程 1024×1024 矩阵回归保留，不等于 Hybrid 已支持矩阵库。','',
'计划书后续仍需解决：可用且可校准的设备活动采集、更多负载与优先级混合/到达序列、稳态公平性、未覆盖 CUDA API 和多 host 线程。暂不将当前原型描述为通用 Hybrid 调度器或生产配置。','',
'## 交付与恢复','',
f"正常 daemon 已恢复为 128 MiB SHM、256 MiB HostMem、g:0.5、auto-prefetch=false；PID {c['daemon_pid']}。封存时 final-state/ 再检查单实例、0 注册进程、SHM 名称有效、实验开关全部关闭及运行二进制 hash 一致。",'',
'完整证据包括 runs/ 的任务日志、退出码、原始采样、每轮 daemon 日志切片、完整 daemon 日志，builds/、diagnostics/、analysis/、review/、source-final/ 的可逆检查 patch 与全部修改/新增源码。scripts/ 可重现步骤；baseline-from-research-b/ 保留前阶段参考。ZIP 逐项校验 manifest hash 和 CRC，封存结果和 ZIP SHA256 写在 artifacts/nixie-hybrid-20261023-seal.json。','']
report='\n'.join(lines)
(h.MIRROR/'README.md').write_text(report);(h.ROOT/'README.md').write_text(report)
print('REPORT_WRITTEN '+str(h.MIRROR/'README.md'),flush=True)
