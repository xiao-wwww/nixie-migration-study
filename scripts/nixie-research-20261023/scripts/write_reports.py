"""Write conclusions from recorded results; never invent missing measurements."""
import collections
import csv
import json
from pathlib import Path
import statistics

BASE=Path(__file__).resolve().parent.parent
REPORTS=BASE/'reports'
REPORTS.mkdir(exist_ok=True)
def read(path):return json.loads(path.read_text())
def table(headers,rows):
    return '| '+' | '.join(headers)+' |\n| '+' | '.join(['---']*len(headers))+' |\n'+''.join('| '+' | '.join(map(str,r))+' |\n' for r in rows)
def write(name,text):(REPORTS/name).write_text(text,encoding='utf-8')

runs=[]
for folder in sorted((BASE/'runs').iterdir()):
    if (folder/'results.json').exists():
        runs.append((folder,read(folder/'metadata.json'),read(folder/'results.json')))
aggregation=read(REPORTS/'analysis-summary.json')
state=read(BASE/'env/final/final-state.json')
failures=[(p.name,r) for p,m,r in runs if r['status']!='PASS']
positive=[(p,m,r) for p,m,r in runs if r.get('diagnostic',{}).get('all_four_direction_events_verified')]
full=[(p,m,r) for p,m,r in positive if r['diagnostic'].get('all_tracked_buffers_evicted')]
phase_rows=[]
by_pattern=collections.defaultdict(list)
for folder,meta,result in full:
    by_pattern[meta['pattern']].append((folder,meta,result))
    controls=[json.loads(x) for x in (folder/'control-events.jsonl').read_text().splitlines()]
    parsed=read(folder/'parser-summary.json')
    for record in controls:
        direction=record['source']+'->'+record['destination']
        observed=parsed['structured_copy_report_counts_by_direction'][direction]
        phase_rows.append(dict(run_id=folder.name,pattern=meta['pattern'],direction=direction,
             logical_wss_bytes=128*1024**2,actual_transferred_bytes=observed['reported_bytes'],
             successful_buffer_copies=observed['successful_copy_reports'],
             controller_roundtrip_ns=record['duration_ns'],
             sum_buffer_operation_ns=observed['duration_ns'],
             semantics='DIAGNOSTIC_FORCED; controller includes CLI/RPC/logging; summed buffer durations may overlap'))
with (REPORTS/'migration_phase_summary.csv').open('w',newline='') as f:
    w=csv.DictWriter(f,fieldnames=list(phase_rows[0]));w.writeheader();w.writerows(phase_rows)
phase_table=[]
for pattern in ('few-large','many-small'):
    for direction in ('gpu->shm','shm->hostmem','hostmem->shm','shm->gpu'):
        rows=[r for r in phase_rows if r['pattern']==pattern and r['direction']==direction]
        phase_table.append([pattern,direction,len(rows),rows[0]['actual_transferred_bytes']/1024**2,
            round(statistics.median(r['controller_roundtrip_ns'] for r in rows)/1e6,3)])

samples=[]
for folder,meta,result in runs:
    if (folder/'samples.jsonl').exists():
        samples.extend(json.loads(x) for x in (folder/'samples.jsonl').read_text().splitlines())
gpu_free=[g['free_bytes'] for s in samples for g in s.get('gpus',[]) if g.get('free_bytes') is not None]
mem_available=[s['meminfo']['values']['MemAvailable'] for s in samples if 'MemAvailable' in s.get('meminfo',{}).get('values',{})]
min_gpu=min(gpu_free)/1024**3
min_host=min(mem_available)/1024**3
with (REPORTS/'sampling_overhead.csv').open() as f:overhead=list(csv.DictReader(f))
overhead_table=[]
for label,interval,sampling in [('off',1,False),('1s',1,True),('250ms',.25,True)]:
    chosen=[r for r in overhead if 'sampler-pilot-' in r['run_id'] and
            r['sampling_configured']==str(sampling) and float(r['sample_interval_seconds'])==interval]
    sample_times=[float(r['median_sample_elapsed_ns'])/1e6 for r in chosen if r['median_sample_elapsed_ns']]
    rates=[float(r['median_task_recorded_iterations_s']) for r in chosen if r['median_task_recorded_iterations_s']]
    overhead_table.append([label,len(chosen),round(statistics.median(sample_times),3) if sample_times else '未采样',
                           round(statistics.median(rates),3) if rates else '未记录'])

gates={
 'gate0':{'status':'PASS','evidence':'Native/A/B/A+B and post-build single/dual full-integrity exit0'},
 'gate1':{'status':'PASS_WITH_LIMITATIONS','evidence':'replayable scripts/raw outputs/status.csv/events.jsonl/monotonic clocks/overhead pilot',
          'limits':['no device kernel timeline','allocation lifetime/hotness trace incomplete']},
 'gate2':{'status':'EXPLORATION_COMPLETE_AUTOMATIC_PRESSURE_UNVERIFIED',
          'evidence':'WSS128/256/512/768MiB; logical cap192m permits128m+128m; cap96m rejects128m',
          'osr':None,'reason':'device-limit is per-process logical cap, not global residency budget'},
 'gate3':{'status':'DIAGNOSTIC_ROUNDTRIP_PASS_AUTOMATIC_MIGRATION_UNVERIFIED',
          'positive_runs':len(positive),'full_residency_runs':len(full),'source':'explicit opt-in diagnostic control',
          'directions':['gpu->shm','shm->hostmem','hostmem->shm','shm->gpu']},
 'gate4':{'status':'NOT_ESTABLISHED','reason':'natural pressure automatic switching/migration baseline and latency decomposition absent'},
 'research_a':{'status':'TRACE_PILOT_ONLY','reason':'equal logical WSS traces exist; actual reserved bytes and CPU operator count differ; no policy/model implemented'},
 'research_b':{'status':'NOT_STARTED'},'research_c':{'status':'NOT_STARTED'}}
(REPORTS/'gates.json').write_text(json.dumps(gates,indent=2,ensure_ascii=False))

write('environment.md',f'''# 环境与最终状态（MEASURED）

Windows 主机上的 Ubuntu-22.04 / biubiu，Ubuntu 22.04.5；Linux 6.6.87.2-microsoft-standard-WSL2。仓库 /home/biubiu/Nixie，HEAD eebf5839a869041e8ee2f342775b4b3041ab2fd0。

RTX 5060 Laptop GPU，NVML 总量8151MiB；Windows/KMD驱动610.74（nvidia-smi工具显示610.53），PyTorch2.9.1+cu128、CUDA12.8，venv /home/biubiu/nixie-test-venv。Rust/cargo1.99.1。原始环境命令输出在 env/20261023-015736-518818/。

Release命令：CUDARC_CUDA_VERSION=12080 RUSTFLAGS='-L native=/usr/lib/wsl/lib' LD_LIBRARY_PATH=/usr/lib/wsl/lib cargo build --release --locked -j 2。build-manifest.json 保存源码diff与二进制SHA256。一次新增诊断代码的编译失败101已保存，修复可见性和Option处理后Release构建退出0；未安装组件。

本轮在采样点观测到的最低物理GPU空闲为{min_gpu:.3f}GiB、最低WSL MemAvailable为{min_host:.3f}GiB；采样不能排除间隔内瞬态。没有观察到GPU reset或物理OOM。96MiB案例的PyTorch“0 bytes free”来自Nixie覆盖的逻辑cudaMemGetInfo，不表示物理显存耗尽。原始采样包含NVML物理free及主机swap。

最终daemon PID {state['daemon']['daemon_pid']}，参数128m/256m/g:0.5/auto-prefetch=false，NIXIE_DIAGNOSTIC_EVICTION和NIXIE_EVENT_TRACE均关闭。注册进程为[]；共享内存{state['shared_memory_bytes']}bytes。最终GPU空闲{state['physical_resources']['gpu_free_bytes']/1024**3:.3f}GiB，WSL MemAvailable {state['physical_resources']['mem_available_bytes']/1024**3:.3f}GiB。详见env/final/。

未更改驱动、系统依赖或共享服务器。sources/同步参考文件未修改。
''')

write('migration_validation.md',f'''# GPU–SHM–HostMem 数据完整性（MEASURED，诊断触发）

共{len(positive)}组正向诊断全部通过，其中7组每方向32MiB，6组将一个任务的全部受管缓冲区搬出并恢复。默认daemon单独测试并明确拒绝GPU源prefetch；只有NIXIE_DIAGNOSTIC_EVICTION=1时允许有界诊断路径。没有把这些操作计作原版自动压力迁移。

完整驻留往返：逻辑WSS均128MiB，few-large每轮受管162MiB（10个物理句柄），many-small每轮150MiB（66个物理句柄），各3轮。PyTorch缓存、随机状态及校验临时空间会进入受管分配，因此受管量大于逻辑WSS。两个模式实际迁移量不相同，不能直接把耗时差解释为分配模式净收益。

每轮证据链：先完成全WSS计算/校验→进入无CUDA操作的HOLD→确认inactive并同步Disable→GPU->SHM后GPU驻留降为0→SHM->HostMem后HostMem有非零数据→HostMem->SHM后HostMem归零→SHM->GPU后GPU驻留恢复精确原值→确认成功H2D事件→release→最终min/max及float64完整checksum一致→exit0。

每个完整案例最终检查33,554,432个FP32元素；few-large8个逻辑张量，many-small128个。真正的活动数据包含在全体受管缓冲区中，因此此验证覆盖活动WSS，而非仅迁移空闲allocator cache。

{table(['模式','方向','N（运行数）','每轮实际MiB','控制往返中位数ms'],phase_table)}

控制往返包含CLI进程、RPC、同步及日志写入，不是纯DMA延迟。migration_metrics.csv另有逐缓冲区CLOCK_MONOTONIC起止、实际bytes、句柄和带宽；并行缓冲区的duration和不能当作整个阶段耗时。N=3仅作pilot，不报告P99或论文性能结论。

代表性原始目录：runs/20261023-021356-169854-diagnostic-full-residency-few-large-r1/，runs/20261023-021431-660781-diagnostic-full-residency-many-small-r1/。其before/after-*状态、control-events.jsonl、daemon.trace.log、task1.log、results.json、events.jsonl互相校验。成功判定要求四个方向的正字节成功事件、无失败copy、驻留闭环及最终正确性；CLI退出0和“Data migration completed”汇总行均不能单独作为成功证据。

本轮证明当前WSL/驱动能完成此规模的真实GPU↔SHM↔HostMem搬运；未验证Disk回退、物理超额分配、任意kernel安全抢占、原版自动evict/restore，或论文规模的Temporal Multiplexing。
''')

write('baseline_report.md',f'''# 基线、压力扫描与测量开销

Gate0：Native单任务、Nixie A、B、A+B均完整校验通过、退出0。原始双进程日志也保存在上一轮nixie-concurrent-20261023目录；本轮新框架再次验证。新Release构建后单/双进程及768MiB工作集回归通过。

工作集扫描：128、256、512MiB的Native/Nixie单/Nixie双全部通过；768MiB Native通过，旧构建Nixie单任务超时后停止扫描。零工作迁移提前返回修补后，768MiB Nixie单/双均通过。故不得把旧失败样本删除，也不得声称一个连续无故障的原版扫描。

192MiB逻辑限额下128MiB单/双均通过；96MiB限额的128MiB申请在已分配96MiB后OutOfMemoryError、exit1，符合当前逻辑分配上限。物理显存仍有余量。这印证g:限额不是全体进程共享驻留预算；oversubscription_matrix.csv的global OSR留空。

SHM128/256/512MiB逐配置检查，HostMem固定256MiB；256和512MiB均通过矩阵及128MiB分配烟雾测试。MAX_ALLOCATION_SIZE=128MiB、既有PID try_reserve需预留256MiB，因此迁移诊断选择512MiB池，不能将配置容量当成实际迁移量。

采样开销pilot（新构建，compute工作负载，固定2秒、20ms轮询，各3轮，交错执行）：

{table(['采样','N','单次采集耗时中位数ms（先逐轮取中位数）','应用循环iterations/s中位数'],overhead_table)}

这些短时pilot包含同步、完整校验和主机暂停，不能证明因果减速或调度公平性；命令耗时彼此并发，sum不能当CPU时间。某些短双任务出现一方仅1次迭代的明显不对称，数据原样保留；调度时间片大于短测试长度也可能解释这一现象，需后续更长、固定工作量/优先级实验验证。

正式Gate4尚未完成：没有自然压力触发的自动迁移基线，也没有kernel设备时间线或yield/evict/restore/resume全分解。不作尾延迟、吞吐收益或公平性优化结论。
''')

write('outstanding_issues.md','''# 未解决问题与下一步

1. 自动迁移压力仍未建立。g:限额是每进程逻辑申请上限；realtime_migrate_task读NVML物理free。当前安全工作集无需自动搬出。下一轮先在隔离实验分支设计单独的aggregate residency budget/admission，与原有logical cap严格分开，在不耗尽物理显存的情况下触发原有自动调度迁移；或在有授权和空闲配额的原生Linux服务器验证。没有服务器授权/连接信息，不会自行占用共享GPU。
2. 零字节迁移曾挂起：旧构建P768单任务ready60s超时、status DeadlineExceeded；GPU/RAM充足。提前返回修补后768单/双通过；尚未证明具体通道关闭/竞态根因。需独立可重复并发回归定位，避免把一次恢复当成彻底解决所有迁移死锁。
3. 原版migration task忽略部分worker/RPC结果，汇总completed不可靠。新增日志与诊断beforeEnable保护减少误判，但没有完整重构为Result传播。CLI prefetch本来就可能吞服务端错误并exit0；本轮以事件、驻留和checksum联合判定。
4. SHM CString/errno已修复；O_CREAT没有O_EXCL、attach仍ftruncate、at_offset加法边界等仍待独立修复。历史deleted-SHM事件的根因不能归因于CString缺陷。
5. Gate1框架已可用，但allocation精确create/free生命周期、可信热度信号、device实际kernel时间线未齐备。ResearchA目前仅同逻辑WSS的few-large/many-small原始trace；尚无热度预测、cost model或策略优化。校验临时空间和Python对象数是混杂因素。
6. Gate4/B/C暂不开始性能或优化结论。先完成真实自动压力迁移、>=5轮固定输入基线、交互/吞吐混合工作负载、公平性与分布，再分别实现和消融。不会将diagnostic-forced数据当原版系统性能。
7. WSL能力边界仍需逐API验证。本轮小规模迁移成功不等于完整UVM、任意pinned容量或NVML功能均支持。[NVIDIA官方WSL指南](https://docs.nvidia.com/cuda/archive/13.1.2/wsl-user-guide/index.html)有相应限制说明。
''')

failure_rows=[[name,r['exit_codes'],'；'.join(r.get('errors',[]))] for name,r in failures]
write('findings.md',f'''# 本轮执行结果（2026-10-23，Asia/Shanghai）

真正推进到可核对的GPU→SHM→HostMem→SHM→GPU迁移和数据恢复闭环。该结果来自默认关闭的显式诊断入口；原版自动压力迁移、Temporal Multiplexing性能、三项优化研究仍未完成。

共{len(runs)}组运行，{len(runs)-len(failures)}PASS、{len(failures)}FAIL，全部保留；{aggregation['task_rows']}条任务汇总；{aggregation['matched_successful_migration_operations']}条可配对的实际成功buffer迁移操作。{len(positive)}组正向迁移含6组全驻留往返（few-large/many-small各3轮）。所有正向诊断四方向都有精确bytes与单调时钟，恢复后完整校验通过。

{table(['阶段','本轮判定'],[['Gate0','PASS：Native/A/B/A+B正确性及退出码'],['Gate1','框架可用：原始日志、CSV/JSONL、时钟、开销pilot；设备时间线/生命周期待补'],['Gate2','安全扫描完成，g:语义已实测；全局驻留压力与OSR未建立'],['Gate3','诊断触发的四向迁移/完整数据PASS；原版自动迁移UNVERIFIED'],['Gate4','正式性能基线未建立'],['Research A/B/C','A仅trace pilot；未宣称优化实现或收益']])}

代码：保留原有open variadic和WSL NVML路径补丁；新增SHM CString/errno修复、4项SHM生命周期测试；空迁移提前返回及1项覆盖所有方向的单测；显式env门控的有界诊断迁移/恢复；opt-in逐buffer事件与错误可见性。共6个仓库文件有diff，详见env/final/git-diff.log（可直接git apply的patch文本）。诊断仅接受inactive目标、限定请求及实际整块选择<=256MiB、显式Disable同步和容量检查，恢复不完整时拒绝Enable。

构建和检查：最终Release build --locked -j2退出0；SHM4/4、空迁移1/1、open Native及sidecar拦截各9项通过（拦截provider明确是libnixiesidecar.so）；解析器纯测试、默认GPU源拒绝、零/超额/错误目的地防护均通过。一次新增代码编译失败101已修复且日志保留。编译保留2项可见性警告；未安装rustfmt或其他依赖。

失败运行：

{table(['run_id','exit codes','记录'],failure_rows)}

第一项是旧构建的真实挂起，已记录并在修补后回归；第二项是预期逻辑预算拒绝，不是物理OOM。原先PYcat SyntaxError仅作为历史损坏脚本证据，不计为本轮Nixie失败。两个任务均可能输出缺少NumPy的非致命警告；本实验无NumPy依赖，未安装依赖。

原始材料在runs/、builds/、tests/、env/、daemons/。reports/results.csv、oversubscription_matrix.csv、sampling_overhead.csv、migration_metrics.csv和migration_phase_summary.csv可直接分析。所有wall/monotonic字段分开；缺失信息留空/null，未用人类可读四舍五入字节伪造精确值。

最终恢复daemon PID {state['daemon']['daemon_pid']}，128m/256m/g:0.5/auto-prefetch=false，诊断和事件开关关闭，0个注册任务，SHM128MiB。未改驱动、未安装系统依赖、未连接共享服务器。全部采样中GPU物理free最低{min_gpu:.3f}GiB、WSL MemAvailable最低{min_host:.3f}GiB；这是离散采样下界观测，不保证瞬时最低值。

下一轮具体任务：补一个真正的aggregate residency budget/admission实验原型，与现有per-process allocation cap分开，使有限128–256MiB工作集能够自动触发原版搬运；先证明自动evict/restore正确性，再建立固定工作量的切换/迁移性能基线。详细边界见outstanding_issues.md。
''')

summary=dict(runs=len(runs),pass_runs=len(runs)-len(failures),fail_runs=len(failures),
             positive_diagnostic_runs=len(positive),full_residency_roundtrips=len(full),
             measured_buffer_copy_operations=aggregation['matched_successful_migration_operations'],
             gpu_free_sampled_min_gib=min_gpu,host_available_sampled_min_gib=min_host,gates=gates,
             source_patch='env/final/git-diff.log',raw_root='/home/biubiu/nixie-experiments/research-20261023')
(REPORTS/'summary.json').write_text(json.dumps(summary,indent=2,ensure_ascii=False))
(BASE/'README.md').write_text('''# Nixie研究执行包

结论入口：[reports/findings.md](reports/findings.md)。环境：[reports/environment.md](reports/environment.md)。真实诊断迁移：[reports/migration_validation.md](reports/migration_validation.md)。尚未完成事项：[reports/outstanding_issues.md](reports/outstanding_issues.md)。

所有结果标为MEASURED；诊断强制迁移与无诊断基线按metadata中的daemon flags和run_class分开。失败样本保留。

本机一键重放（WSL biubiu，现有仓库/venv；约数分钟，保存新运行，不覆盖旧目录）：

```sh
python3 /home/biubiu/nixie-experiments/research-20261023/scripts/reproduce.py
```

重放会使用仓库当前已打补丁源码进行--locked构建、顺序重启单daemon、执行基线/工作集/逻辑限额/诊断迁移，最后恢复128m/256m/g:0.5/auto-prefetch=false。发现其他注册任务将停止；GPU空闲<1GiB或主机可用内存<768MiB时停止。不会安装依赖/改驱动/自动使用服务器。诊断源码开关默认关闭。请先查看env/final/git-diff.log了解源码修改；本包没有替用户提交或推送Git。

也可分别执行scripts/launcher.py audit、scripts/build_release.py、scripts/launcher.py baseline、scripts/pilot_matrix.py、scripts/post_build_validation.py、scripts/diagnostic_migration.py、scripts/diagnostic_full_residency.py、scripts/finalize.py。scripts/parser.py --run-dir <DIR>重建events，scripts/analyze.py --root <ROOT>重建CSV，scripts/write_reports.py生成报告。保留原始stdout/stderr、commands、metadata、二进制hash、配置和精确退出码。

迁移控制演示只在当前机器、显式启用诊断daemon及HOLD屏障下运行，不能将脚本中的gpu->shm命令直接用于普通daemon或任意活跃进程。
''',encoding='utf-8')
print(json.dumps(summary,ensure_ascii=False,indent=2))
