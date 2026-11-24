"""Read-only capacity analysis and source audit for the next hybrid stage."""
import csv
import hashlib
import itertools
import json
from pathlib import Path

ROOT=Path('/home/biubiu/nixie-experiments/auto-residency-20261023')
REPO=Path('/home/biubiu/Nixie')
OUT=ROOT/'research-c';OUT.mkdir(exist_ok=True)
rows=[]
for folder in sorted((ROOT/'runs').iterdir()):
    if not (folder/'results.json').exists() or not (folder/'samples.jsonl').exists():continue
    result=json.loads((folder/'results.json').read_text());meta=json.loads((folder/'metadata.json').read_text())
    if result['status']!='PASS' or meta['backend']!='nixie':continue
    tasks=[r for r in result['task_results'] if r and r.get('success')]
    if len(tasks)<2:continue
    pids={r['pid'] for r in tasks};first_complete=min(r['monotonic_ns'] for r in tasks)
    chosen=None
    for line in (folder/'samples.jsonl').read_text().splitlines():
        sample=json.loads(line)
        processes=sample.get('nixie_process_json') or []
        resident={p['pid']:sum(a['total_size'] for a in p['allocations']) for p in processes if p['pid'] in pids}
        if set(resident)==pids and all(resident.values()) and result['go_monotonic_ns']<=sample['monotonic_ns']<first_complete:
            chosen=(sample,resident);break
    if not chosen:continue
    sample,resident=chosen
    for budget_mib in (224,288,512):
        fits=[]
        for count in range(1,len(resident)+1):
            fits.extend(group for group in itertools.combinations(sorted(resident),count)
                        if sum(resident[p] for p in group)<=budget_mib*1024**2)
        best=max(fits,key=lambda group:(len(group),-sum(resident[p] for p in group)),default=())
        rows.append(dict(run_id=folder.name,measured_source='non-atomic per-process total managed VMM snapshot',
            sample_monotonic_ns=sample['monotonic_ns'],observed_managed_bytes_by_pid=json.dumps(resident),
            hypothetical_budget_mib=budget_mib,candidate_max_group_size=len(best),
            candidate_pids=json.dumps(best),candidate_managed_bytes=sum(resident[p] for p in best),
            prediction_status='HYPOTHESIS_OFFLINE_ONLY',runtime_admission_or_performance_proven=False))
with (OUT/'offline_group_capacity.csv').open('w',newline='') as f:
    w=csv.DictWriter(f,fieldnames=list(rows[0]) if rows else ['run_id']);w.writeheader();w.writerows(rows)
source_files=['src/daemon/src/runtime/schedule/scheduler.rs','src/daemon/src/runtime/schedule/policy.rs',
              'src/sidecar/src/schedule/mod.rs','src/sidecar/src/intercept_launch.rs','src/sidecar/src/intercept.rs']
manifest={}
for name in source_files:
    target=OUT/'source-audit'/name;target.parent.mkdir(parents=True,exist_ok=True)
    data=(REPO/name).read_bytes();target.write_bytes(data);manifest[name]=hashlib.sha256(data).hexdigest()
(OUT/'audit-manifest.json').write_text(json.dumps(dict(source_sha256=manifest,
    source_inspection_findings=[
       'Daemon ActiveClientState stores one PID, not an active set.',
       'Current planner distinguishes one active PID from potential migration victims; that invariant must be changed before spatial groups.',
       'Launch permission is released before the runtime launch call in intercept_launch.rs; source inspection identifies a possible admission/Disable interleaving, not an observed data-corruption result.',
       'Disable uses warning-only CUDA synchronization checks and a TODO explicitly marks capture handling unsound.',
       'Two registered processes and budget co-fit do not demonstrate simultaneous device kernel execution.'],
    runtime_status='HYBRID_RUNTIME_NOT_IMPLEMENTED_OR_VALIDATED',
    offline_cases=len(rows)),indent=2))
(OUT/'feasibility.md').write_text('''# Research C：Hybrid 可行性审计

本文件是源码审计与离线容量计算，不是 Hybrid 运行结果。`offline_group_capacity.csv` 的输入来自真实进程快照，但分组是离线假设；快照跨进程非原子，也不预测后续新增分配。

当前 daemon 的 `ActiveClientState` 仅保存一个 PID；迁移规划器依据这个单活跃进程选择可迁出的对象。直接减少 Disable 调用会让仍在运行的进程成为迁移候选，不能沿用现有正确性假设。

`intercept_launch.rs` 先取得运行许可，再调用实际 CUDA 运行时函数。许可函数返回后锁已释放，源码存在 Disable 与提交之间可能交错的窗口。`schedule/mod.rs` 的 capture 路径还带有 unsound TODO，CUDA 同步错误只记录警告。这些是源码审计发现，并不等于本轮观察到数据损坏。

因此，本轮没有开启多活跃进程的 Hybrid 模式，也没有将 Native 双进程吞吐优势写成 Nixie Hybrid 收益。下一实现单元需要：

1. 按 GPU 管理 active set 与 generation，实际提交持有可追踪的许可；Disable 关闭新提交后等待旧提交退出并确认 CUDA 同步成功。
2. 迁移前停止并确认整个 victim active group；失败时保持暂停并回滚，禁止带残留 off-GPU handle 的进程恢复。
3. 在同一代元数据上预留整个 group 的 managed residency 与待分配量；保留物理空闲安全余量，不能用跨进程 status 相加作为原子准入依据。
4. 先做无迁移、低压力的 spatial 组正确性，再测试 group 切换与迁移；保留相同时间片的 temporal 对照。
5. 用设备时间线确认真正重叠的内核执行，报告交互尾延迟、批处理吞吐与饥饿情况；CPU Enable 重叠只能证明许可重叠。

本阶段结果：容量上存在可共同驻留的候选组合；实际 Hybrid 调度、安全性和性能收益均仍未验证。
''',encoding='utf-8')
print(json.dumps(dict(offline_rows=len(rows),status='HYBRID_RUNTIME_NOT_IMPLEMENTED_OR_VALIDATED')))
