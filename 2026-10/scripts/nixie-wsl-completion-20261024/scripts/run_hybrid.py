"""Explicit, opt-in experimental runner. Importing this module starts no jobs.

Use the spatial gate before the hybrid gate. Matrix/profiler runs are separate
cohorts; no result is silently promoted from CPU permission overlap to CUDA
device concurrency. All commands use the existing WSL environment only.
"""
import argparse
import hashlib
import json
from pathlib import Path
import random

import launcher as h
from validate_hybrid import validate

DESIGN=dict(status='PREDECLARED_PILOT',cohort='cublas-coverage-v4-regression',seed=39107,
    device=0,large_vmm_residency_scope=True,physical_free_guard_mib=1024,
    default_wss_mib=96,iterations_each=500,poll_ms=5,quantum_ms=250,
    policies=['native','temporal-fifo','hybrid-fifo'],pilot_repeats=3,comparison_repeats=5,
    correctness='Every tensor checked using full min/max and float64 checksum, fixed target iterations',
    temporal_control='NIXIE_HYBRID_MAX_ACTIVE=1 and NIXIE_RESEARCH_SCHEDULER=fifo, same protocol, quantum, buffers, inputs and budget',
    hybrid='NIXIE_HYBRID_MAX_ACTIVE=2 opt-in; group and admission/quiescence records independently checked',
    device_overlap='Not inferred from CPU permissions. Separate profiler cohort and independent trace analysis required',
    exclusions='Allocation and ATen elementwise only in hybrid cohort. cuBLAS/torch.mm, capture/graph, async allocator and third-party/driver launch APIs are excluded pending verified hook coverage; no default-Nixie natural-pressure claim')


def start(cap=None,hybrid=False,trace=True):
    for key in ('NIXIE_RESIDENCY_BUDGET_MIB','NIXIE_RESEARCH_SCHEDULER','NIXIE_HYBRID_MAX_ACTIVE','NIXIE_RESEARCH_QUANTUM_MS'):
        h.ENV.pop(key,None)
    if cap is not None:
        h.ENV['NIXIE_RESIDENCY_BUDGET_MIB']=str(cap)
        h.ENV['NIXIE_RESEARCH_SCHEDULER']='fifo'
        h.ENV['NIXIE_HYBRID_MAX_ACTIVE']='2' if hybrid else '1'
    if hybrid:
        if cap is None:
            raise ValueError('Hybrid requires an explicit shared managed-residency budget')
        h.ENV['NIXIE_HYBRID_MAX_ACTIVE']='2'
    config=h.start_daemon(shmem='512m' if cap else '128m',event_trace=trace)
    config.update(residency_budget_mib=cap,global_residency_budget_bytes=cap*h.MIB if cap else None,
        research_scheduler='fifo' if cap else None,hybrid_max_active=(2 if hybrid else 1) if cap else None,
        experiment_mode='HYBRID_ACTIVE_SET_PROTOTYPE' if hybrid else ('TEMPORAL_RESIDENCY_PROTOTYPE' if cap else 'DEFAULT_DISABLED'))
    h.save_json(h.ROOT/'current-daemon.json',config)
    return config


def priorities(folder,processes,result):
    for ready in result['ready']:
        h.command(folder,f'priority-task{ready["task"]}',
                  [h.NIXIE,'priority','set','--pid',str(ready['pid']),'interactive'])
    result['fixed_priorities']={str(r['task']):'interactive' for r in result['ready']}


def case(name,cap=288,hybrid=True,backend='nixie',tasks=(1,2,3),iterations=None,
         wss=96,mode='allocation',repeat=1,profile=False,matrix_repeat=1,elementwise_repeat=1,poll_ms=None,require_migration=False):
    iterations=iterations or DESIGN['iterations_each']
    poll=DESIGN['poll_ms'] if poll_ms is None else poll_ms
    arguments={task:['--iterations',str(iterations),'--poll-ms',str(poll),
                     '--matrix-repeat',str(matrix_repeat),'--elementwise-repeat',str(elementwise_repeat)]+(['--profile'] if profile else []) for task in tasks}
    folder,result=h.run_case(name,backend=backend,tasks=tasks,mode=mode,wss=wss,
        seconds=80,hold=0,interval=.5,poll_ms=poll,task_arguments=arguments,
        before_go=priorities if backend=='nixie' else None)
    meta=json.loads((folder/'metadata.json').read_text())
    local_design=dict(DESIGN,iterations_each=iterations,poll_ms=poll,matrix_repeat=matrix_repeat,
                      elementwise_repeat=elementwise_repeat,profiler=profile)
    meta.update(research_c=True,hybrid_design=local_design,repeat=repeat,
        experiment_mode='HYBRID_ACTIVE_SET_PROTOTYPE' if hybrid else 'TEMPORAL_CONTROL' if backend=='nixie' else 'NATIVE_CONTROL',
        global_residency_budget_bytes=cap*h.MIB if cap else None,
        hybrid_max_active=(2 if hybrid else 1) if cap and backend=='nixie' else None,
        task_specs={str(task):dict(wss_mib=wss if mode in ('allocation','mixed') else 12,
            iterations=iterations,poll_ms=poll,pattern='few-large',matrix_repeat=matrix_repeat,
            elementwise_repeat=elementwise_repeat) for task in tasks},
        source_scope='Prototype opt-in on existing patched checkout; no claim of default Nixie hybrid behavior',
        device_overlap_status='SEPARATE_PROFILER_ANALYSIS_PENDING' if profile else 'UNMEASURED')
    h.save_json(folder/'metadata.json',meta)
    validation=validate(folder,require_migration,hybrid and backend=='nixie')
    result['hybrid_validation']=validation
    if validation['status']!='PASS':
        result['status']='FAIL'
        result['errors']+=validation['errors']
    h.save_json(folder/'results.json',result)
    h.mirror(folder)
    print('HYBRID_CHECK='+json.dumps(dict(path=str(folder),**validation)),flush=True)
    if result['status']!='PASS':
        raise RuntimeError('Hybrid evidence gate failed; stopped: '+str(folder))
    return folder,result


def design_snapshot(phase):
    folder=h.ROOT/'design';folder.mkdir(parents=True,exist_ok=True)
    record=dict(DESIGN,phase=phase,timestamp_ns=h.time.time_ns(),monotonic_ns=h.time.monotonic_ns(),
                script_sha256={p.name:hashlib.sha256(p.read_bytes()).hexdigest() for p in h.SCRIPTS.glob('*.py')})
    h.save_json(folder/(h.stamp()+'-'+phase+'.json'),record)
    h.mirror(folder)


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('phase',choices=['regression','spatial-smoke','hybrid-smoke','pilot','matrix','profile','restore'])
    p.add_argument('--repeats',type=int,default=None)
    a=p.parse_args()
    h.ROOT.mkdir(parents=True,exist_ok=True)
    design_snapshot(a.phase)
    if a.phase=='restore':
        start(None,False,False)
    elif a.phase=='regression':
        start(None,False,False)
        case('flags-off-correctness-regression',cap=None,hybrid=False,tasks=(1,2),
             iterations=40,wss=12,mode='correctness')
    elif a.phase=='spatial-smoke':
        start(512,True)
        case('spatial-cap512-smoke',cap=512,tasks=(1,2),iterations=160)
    elif a.phase=='hybrid-smoke':
        start(288,True)
        case('hybrid-cap288-smoke',iterations=250,require_migration=True)
    elif a.phase=='pilot':
        start(512,True)
        case('spatial-cap512-gate',cap=512,tasks=(1,2),iterations=250)
        start(288,True)
        for repeat in range(1,(a.repeats or DESIGN['pilot_repeats'])+1):
            case(f'hybrid-cap288-r{repeat}',repeat=repeat,require_migration=True)
    elif a.phase=='matrix':
        order=[]
        rng=random.Random(DESIGN['seed'])
        for repeat in range(1,(a.repeats or DESIGN['comparison_repeats'])+1):
            policies=DESIGN['policies'].copy();rng.shuffle(policies)
            order.extend((repeat,policy) for policy in policies)
        h.save_json(h.ROOT/'design'/'comparison-order.json',order)
        for repeat,policy in order:
            backend='native' if policy=='native' else 'nixie'
            hybrid=policy=='hybrid-fifo'
            start(288,hybrid)
            case(f'comparison-{policy}-r{repeat}',repeat=repeat,backend=backend,hybrid=hybrid,
                 require_migration=backend=='nixie')
    else:
        for backend,hybrid,policy in [('native',False,'native'),('nixie',False,'temporal-fifo'),('nixie',True,'spatial-fifo')]:
            start(512,hybrid)
            case(f'profile-{policy}',cap=512,backend=backend,hybrid=hybrid,tasks=(1,2),
                 mode='allocation',wss=128,iterations=100,poll_ms=0,profile=True,elementwise_repeat=16)


if __name__=='__main__':
    main()
