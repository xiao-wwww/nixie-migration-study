"""Validate the completed cohort, restore normal daemon, and create a reviewable evidence bundle."""
import csv
import hashlib
import json
from pathlib import Path
import shutil
import subprocess
import sys
import time
import zipfile

from run_pilot import start,h

def read(path):return json.loads(path.read_text())
def rows(path):return list(csv.DictReader(path.open()))
def run_analysis(name):
    code,output=h.command(h.ROOT/'reports',name,[sys.executable,str(h.SCRIPTS/(name+'.py'))],timeout=180)
    print(name+' COMPLETE',flush=True)

def main():
    cohort=[]
    for folder in (h.ROOT/'runs').iterdir():
        if not (folder/'metadata.json').exists() or not (folder/'results.json').exists():continue
        meta=read(folder/'metadata.json');result=read(folder/'results.json')
        if meta.get('research_cohort')=='v2-cleanup-guard':
            assert result['status']=='PASS',str(folder)
            cohort.append((meta['research_policy'],meta['repeat']))
    expected={(p,r) for p in ('original','fifo','bytes','allocation','allocation-no-aging','native') for r in range(1,7)}
    assert len(cohort)==36 and set(cohort)==expected,'Cohort incomplete: '+str(cohort)
    (h.ROOT/'reports').mkdir(exist_ok=True)
    for name in ('summarize','analyze_switch_and_mixed','analyze_research_b','allocation_cost_model','research_c_feasibility'):
        run_analysis(name)
    final_b=read(h.ROOT/'research-b/summary.json')
    final_groups=[r for r in final_b['groups'] if r['cohort']=='v2-cleanup-guard']
    assert len(final_groups)==6 and all(r['N_total']==r['N_pass']==6 for r in final_groups)
    # All experiments are finished before changing daemon configuration.
    for name in ('NIXIE_RESEARCH_SCHEDULER','NIXIE_RESIDENCY_BUDGET_MIB','NIXIE_DIAGNOSTIC_EVICTION','NIXIE_EVENT_TRACE'):
        h.ENV.pop(name,None)
    config=start()
    pid=config['daemon_pid']
    observed={}
    for item in (Path('/proc')/str(pid)/'environ').read_bytes().split(b'\0'):
        if b'=' not in item:continue
        key,value=item.split(b'=',1)
        if key.decode() in ('LD_LIBRARY_PATH','NIXIE_RESEARCH_SCHEDULER','NIXIE_RESIDENCY_BUDGET_MIB','NIXIE_DIAGNOSTIC_EVICTION','NIXIE_EVENT_TRACE'):
            observed[key.decode()]=value.decode()
    assert not any(k.startswith('NIXIE_') for k in observed),observed
    h.check_shm(pid)
    config.update(verified_process_environment=observed,experiments_finished=True)
    h.save_json(h.ROOT/'handoff-daemon.json',config)
    h.audit()
    source=h.ROOT/'source-final';source.mkdir(exist_ok=True)
    h.command(source,'git-status',['git','status','--short'])
    h.command(source,'git-diff-check',['git','diff','--check'])
    _,patch=h.command(source,'git-diff',['git','diff','--binary','--no-ext-diff','HEAD'])
    _,tracked=h.command(source,'changed-files',['git','diff','--name-only','HEAD'])
    _,untracked=h.command(source,'untracked-files',['git','ls-files','--others','--exclude-standard'])
    names=tracked.splitlines()+[n for n in untracked.splitlines() if n.endswith('.rs')]
    hashes={}
    for name in names:
        original=h.REPO/name;target=source/'files'/name;target.parent.mkdir(parents=True,exist_ok=True)
        data=original.read_bytes();target.write_bytes(data);hashes[name]=hashlib.sha256(data).hexdigest()
        if name in untracked.splitlines():
            code,extra=h.command(source,'new-source-'+original.stem,['git','diff','--no-index','--','/dev/null',name],required=False)
            assert code==1,(code,name)
            patch+='\n'+extra
    (source/'complete.patch').write_text(patch)
    h.save_json(source/'manifest.json',dict(source_files_sha256=hashes,git_head=subprocess.check_output(['git','rev-parse','HEAD'],cwd=h.REPO,text=True).strip(),
        binary_sha256={p.name:hashlib.sha256(p.read_bytes()).hexdigest() for p in (Path(h.NIXIE),h.REPO/'target/release/libnixiesidecar.so')},
        commit_or_push_performed=False))
    write_report(final_groups,config)
    # Scripts execute from the Windows mirror; bundle their exact versions as well.
    shutil.copytree(h.SCRIPTS,h.ROOT/'scripts',dirs_exist_ok=True,ignore=shutil.ignore_patterns('__pycache__'))
    files=[]
    for path in sorted(h.ROOT.rglob('*')):
        if path.is_file() and path.name!='file-manifest.json' and '__pycache__' not in path.parts:
            data=path.read_bytes();files.append(dict(path=str(path.relative_to(h.ROOT)),bytes=len(data),sha256=hashlib.sha256(data).hexdigest()))
    h.save_json(h.ROOT/'file-manifest.json',dict(created_timestamp_ns=time.time_ns(),files=files))
    h.mirror(h.ROOT)
    archive=h.MIRROR.parent/'nixie-auto-residency-20261023-evidence.zip'
    assert not archive.exists(),'Preserve existing archive; choose a new version'
    with zipfile.ZipFile(archive,'w',compression=zipfile.ZIP_DEFLATED,compresslevel=6) as bundle:
        for path in sorted(h.MIRROR.rglob('*')):
            if path.is_file() and '__pycache__' not in path.parts:bundle.write(path,str(path.relative_to(h.MIRROR)))
    with zipfile.ZipFile(archive) as bundle:
        assert bundle.testzip() is None
        for entry in files:
            data=bundle.read(entry['path']);assert len(data)==entry['bytes'] and hashlib.sha256(data).hexdigest()==entry['sha256'],entry['path']
    info=dict(path=str(archive),bytes=archive.stat().st_size,sha256=hashlib.sha256(archive.read_bytes()).hexdigest(),
              manifest_verified_files=len(files),crc_verified=True)
    h.save_json(archive.with_suffix('.manifest.json'),info)
    print('EVIDENCE_BUNDLE='+json.dumps(info),flush=True)

def write_report(groups,config):
    summary=read(h.ROOT/'reports/current-summary.json')
    validation=rows(h.ROOT/'reports/evidence_validation.csv')
    pressure=rows(h.ROOT/'reports/automatic_pressure.csv')
    mixed=rows(h.ROOT/'reports/mixed_work_summary.csv')
    switches=read(h.ROOT/'reports/switch_cpu_summary.json')
    model=read(h.ROOT/'research-a/model.json')
    fixed=rows(h.ROOT/'reports/fixed_work_summary.csv')
    good=[r for r in pressure if r['status']=='PASS']
    d2h=sum(int(r['gpu_to_shm_bytes']) for r in good);h2d=sum(int(r['shm_to_gpu_bytes']) for r in good)
    admissions=[int(r['max_admitted_bytes']) for r in validation if r['max_admitted_bytes']]
    failures=[r for r in validation if r['assessed_status']!='PASS']
    def table(headers,records):
        return '| '+' | '.join(headers)+' |\n| '+' | '.join('---' for _ in headers)+' |\n'+''.join('| '+' | '.join(map(str,row))+' |\n' for row in records)
    fixed_table=table(['配置','重复/通过','完成耗时中位数(s)','总吞吐(iter/s)','单次操作最大等待中位数(ms)'],
        [(r['group'],r['N_pass']+'/'+r['N_total'],f"{float(r['makespan_seconds_median']):.3f}",f"{float(r['aggregate_iterations_per_second_median']):.2f}",f"{float(r['host_operation_max_ms_median']):.1f}") for r in fixed])
    mixed_table=table(['配置','重复/通过','请求P95中位数(ms)','批处理吞吐中位数(iter/s)'],
        [(r['group'],r['N_pass']+'/'+r['N_total'],f"{float(r['request_p95_ms_median']):.3f}",f"{float(r['batch_iterations_per_second_median']):.2f}") for r in mixed])
    b_table=table(['策略','重复/通过','完成耗时中位数(s)','迁移量中位数(MiB)','最长内核许可等待中位数(ms)','有限任务Jain中位数'],
        [(r['policy'],str(r['N_pass'])+'/'+str(r['N_total']),f"{r['makespan_seconds_median']:.3f}",f"{r['migration_bytes_median']/1024**2:.1f}",'-' if r['policy']=='native' else f"{r['kernel_block_max_ms_median']:.1f}",f"{r['finite_job_jain_median']:.3f}") for r in groups])
    by_policy={r['policy']:r for r in groups}
    fifo=by_policy['fifo'];allocation=by_policy['allocation'];no_aging=by_policy['allocation-no-aging']
    local_time_gain=(1-allocation['makespan_seconds_median']/fifo['makespan_seconds_median'])*100
    local_bytes_gain=(1-allocation['migration_bytes_median']/fifo['migration_bytes_median'])*100
    scores=[r for r in model['scores'] if r['split'] in ('leave_run_out','automatic_before_policy','research_b_policy_holdout') and r['direction'] in ('gpu->shm','shm->gpu')]
    a_table=table(['验证集','方向','模型','样本数','WAPE(%)','MAE(ms)'],
        [(r['split'],r['direction'],r['model'],r['N'],f"{r['wape']*100:.2f}",f"{r['mae_ms']:.2f}") for r in scores])
    migration=switches['migration_workload_switches'];kernel=switches['workload_launch_wait_by_kind']['Kernel']
    failures_table=table(['失败轮次','保留原因'],[(r['run_id'],r['errors']) for r in failures])
    report=f'''# Nixie 后续研究执行记录：自动驻留预算与成本感知调度

本阶段共 {summary['runs']} 个真实运行记录，独立复核 {summary['pass_runs']} PASS、{summary['fail_runs']} FAIL。失败记录保留，未改写为通过。计划书仍有未验证部分，不能据此宣称全部研究完成。

## 已实测的范围

在用户的 WSL2 Ubuntu 22.04、RTX 5060 Laptop、PyTorch 2.9.1+cu128 环境直接执行。未安装系统依赖，未修改驱动，未提交或推送代码。上阶段的双进程注册、Task1=1024/Task2=2048，以及诊断 GPU→SHM→HostMem→SHM→GPU 全量校验仍见前一证据包。本包是在其基础上增加的实验。

原有 `g:0.5` 是每进程逻辑分配上限。本轮另加显式 opt-in 的 `NIXIE_RESIDENCY_BUDGET_MIB`，约束跨进程、每物理 GPU 的大块 VMM handle 驻留总量。它不包含所有原生 CUDA 分配和上下文开销，不能称为物理整卡显存超配。测试保留至少1GiB物理空闲余量。

224MiB预算下，两项128MiB逻辑WSS的 OSR=256/224≈1.143；三项96MiB为288/224≈1.286。实际准入包含PyTorch管理池等额外 handle，用串行化准入事件核验；跨进程 `status` 快照非原子，不能替代准入证明。所有通过且带显式预算的实验，成功 GPU→SHM 合计 {d2h:,} bytes、SHM→GPU 合计 {h2d:,} bytes，取消操作不计入成功字节。

迁移由分配与运行许可请求触发，没有人工 prefetch/evict 命令；这证明新增驻留预算原型在这些负载上自动迁出和恢复。默认原始 Nixie 在自然物理显存压力下的同等行为仍未证实。

## 固定工作量基线

每任务128MiB、300次更新，输入、随机种子、轮询间隔保持一致。每配置五轮。完成时间从共同 GO 到最后完整校验完成，排除进程启动。Native single与dual总工作量不同；等任务数配置之间才可直接比较。

{fixed_table}
该小负载中，默认Nixie双任务总耗时约为Native双任务两倍。不能把增加迁移原型后仍正确运行解释成吞吐提高。操作P95会漏掉少数长时间暂停，因此保留最大值和总完成时间。有限任务Jain按任务完成率计算，不等于稳定运行时的SM份额公平性。

## 交互与批处理混合负载

交互任务64MiB、20次请求、请求间隔200ms；批处理128MiB、5000次更新、间隔1ms。Nixie分别固定为interactive和batch优先级。每配置三轮，属于pilot；20个请求不足以稳健报告P99。

{mixed_table}
这些结果显示压力下迁移会增加交互延迟；没有观察到新增预算原型普遍改善延迟或吞吐的证据。

## 切换时间分解

三轮224MiB双任务时间线中，工作阶段且含实际迁移的切换共有 {migration['switch_cpu_ms']['N']} 次。切换CPU耗时中位数 {migration['switch_cpu_ms']['median']:.3f}ms，迁移任务区间 {migration['migration_task_ms']['median']:.3f}ms，Enable RPC {migration['enable_rpc_ms']['median']:.3f}ms。工作阶段内核许可阻塞中位数 {kernel['blocked_ms']['median']:.3f}ms，其中选中之前等待 {kernel['wait_before_switch_start_ms']['median']:.3f}ms，选中到CPU恢复 {kernel['switch_start_to_cpu_resume_ms']['median']:.3f}ms。

全部使用实际 CLOCK_MONOTONIC。Disable与迁移准备可能重叠，不能直接相加；迁移区间含RPC与同步，不是独立DMA时间。CPU许可恢复不等于设备首个内核执行，设备首内核时间仍为未测。

## Research A：分配规模与物理buffer数量的成本模型

训练集固定为上阶段13个诊断运行，按整个运行留一验证；本阶段自动迁移是独立外部验证，没有用测试集重新拟合。预测目标是逐buffer成功操作时间之和，不是应用关键路径。

{a_table}
所有模型输出明确标为 PREDICTED，实际目标为 MEASURED。HostMem方向未显示一致改善，见完整CSV。该模型尚无热度、生命周期和重用距离特征，也不是新的迁出策略。

## Research B：真实调度器对照与消融

三任务各96MiB、400次更新；每轮一个many-small、两个few-large，轮换many-small所属任务编号。每策略六轮。系数在实验前由旧训练集冻结，顺序使用固定随机种子。所有实验调度器使用相同250ms cooldown；fifo为时间片控制，bytes用字节成本排序，allocation加入物理buffer数量，allocation-no-aging移除老化。带老化的策略使用20ms/秒等待奖励、1500ms超时提升；受CUDA/RPC响应影响，配置阈值不是硬实时保证。original保留原调度器的原始cooldown，native提供相同工作量的外部对照。

{b_table}
本机六轮中，allocation相对相同时间片fifo的迁移量中位数减少 {local_bytes_gain:.2f}%，完成时间中位数缩短 {local_time_gain:.2f}%；但每轮最长内核许可等待的中位数从 {fifo['kernel_block_max_ms_median']:.1f}ms 升至 {allocation['kernel_block_max_ms_median']:.1f}ms。no-aging为 {no_aging['kernel_block_max_ms_median']:.1f}ms。Native的“-”表示没有Nixie运行许可阻塞测量。allocation没有优于bytes-only的完成时间，也没有比原始长时间片策略更快；收益取决于选择的对照与目标，不能宣称全面改进。

模型仅估计 incoming off-GPU H2D service，未包含victim迁出、额外层级跳转或完整切换成本。比较original与fifo包含时间片变化；成本排序必须与同时间片fifo比较。迁移字节减少不自动代表完成时间、尾延迟或公平性改善。六轮小规模固定负载只能刻画本机条件，不能推出服务器或大模型收益。

## 失败、修复与复核

{failures_table}
第一次原型重复在任务结束后出现CUDA上下文销毁时的后台panic/RPC失败；已增加上下文结束、实际进程消失与取消传播处理。Research B最初的no-aging轮在最终校验后出现event销毁/内存释放的DEINITIALIZED警告，该轮仍保留FAIL；后续将清理中的上下文销毁正确传成AlreadyFreed取消，停止后续CUDA清理并在释放元数据锁后清理驻留。其他CUDA错误仍报告失败，不伪造复制成功。整个v2对照在相同最终二进制上重新执行。

本阶段最终编译通过；common七项、迁移取消一项、调度十三项测试通过，其中调度包含成本排序、优先级、老化和FIFO控制的检查。通过实验还逐项检查完整数据校验、退出码、后台错误、迁移失败、取消时间以及驻留预算，不能只看退出码0。

## Gate与后续实现

| 项目 | 当前真实状态 |
| --- | --- |
| Gate0 正确性/注册 | 已通过；原始双矩阵及新负载完整校验 |
| Gate1 实验工具与时钟 | 日志、资源采样、CPU切换分解已实现；设备首内核未测 |
| Gate2 受控压力 | 新增全局managed residency预算原型已验证；默认自然物理压力未证实 |
| Gate3 迁移通路 | 前阶段诊断四方向已验证；本阶段自动GPU↔SHM已验证；自动HostMem压力未证实 |
| Gate4 对照 | 五轮固定基线、三轮混合pilot、六轮调度对照已完成；本机小规模范围 |
| A | 成本预测原型与独立验证已完成；热度/生命周期迁出策略未实现 |
| B | 可关闭的真实调度原型及消融已完成；不宣称普遍性能收益 |
| C | 源码与离线容量审计已完成；Hybrid runtime尚未实现或验证 |

C的具体实现条件与源码快照见 `research-c/feasibility.md`。现有单活跃PID模型、提交许可与实际CUDA调用之间的交错窗口、capture TODO和同步错误传播都必须先处理，才能把共同驻留扩展成可迁移的多活跃组。离线候选组合不等于实际设备并发。

## 环境交接与证据

已恢复普通daemon：PID {config['daemon_pid']}，128MiB SHM、256MiB HostMem、`g:0.5`、auto-prefetch=false；驻留预算、诊断迁移、成本调度和事件追踪实验开关均关闭。确认只有一个daemon、共享内存名有效、没有残留注册任务。源码修改保留在工作树，无commit/push。

完整patch（包含新增未跟踪Rust文件）及逐文件SHA256在 `source-final/`；每次构建和每轮运行均保留二进制/工作负载哈希、两或三任务日志、退出码、daemon记录和资源采样。`file-manifest.json`与同目录外的ZIP manifest供校验。旧诊断训练原始证据保留在前一包 `nixie-research-20261023-evidence.zip`，SHA256为955dee4662a04cfe20fff6c4a9f7ddc37b2a4845d6f95e12513029f10a3b2b41；本包另含训练特征表和预测表。
'''
    (h.ROOT/'README.md').write_text(report,encoding='utf-8')
    h.save_json(h.ROOT/'reports/gates.json',dict(default_natural_pressure_proven=False,
        automatic_managed_residency_prototype_verified=True,automatic_hostmem_pressure_verified=False,
        device_first_kernel_timing_measured=False,research_a='PREDICTOR_PROTOTYPE',research_b='LOCAL_FIXED_WORK_ABLATIONS',
        research_c='SOURCE_AND_OFFLINE_AUDIT_ONLY',full_research_plan_complete=False,
        runs=summary['runs'],pass_runs=summary['pass_runs'],fail_runs=summary['fail_runs']))

if __name__=='__main__':main()
