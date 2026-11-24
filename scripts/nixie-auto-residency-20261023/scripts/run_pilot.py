"""Automatic migration pilot. No prefetch or diagnostic eviction commands."""
import json
from pathlib import Path
import sys

import launcher as h

h.ROOT=Path('/home/biubiu/nixie-experiments/auto-residency-20261023')
h.MIRROR=Path(__file__).resolve().parent.parent
h.ROOT.mkdir(parents=True,exist_ok=True)
h.ENV.pop('NIXIE_RESIDENCY_BUDGET_MIB',None)

def start(cap=None):
    if cap is None:h.ENV.pop('NIXIE_RESIDENCY_BUDGET_MIB',None)
    else:h.ENV['NIXIE_RESIDENCY_BUDGET_MIB']=str(cap)
    config=h.start_daemon(shmem='512m' if cap else '128m',event_trace=cap is not None)
    config.update(residency_budget_mib=cap,global_residency_budget_bytes=cap*1024**2 if cap else None,
        experiment_mode='AUTOMATIC_RESIDENCY_BUDGET_PROTOTYPE' if cap else 'DEFAULT_DISABLED')
    h.save_json(h.ROOT/'current-daemon.json',config)
    return config

def case(name,cap=None,seconds=10,mode='allocation',tasks=(1,2)):
    path,result=h.run_case(name,tasks=tasks,mode=mode,wss=128,seconds=seconds,hold=2,
                           interval=.5)
    meta=json.loads((path/'metadata.json').read_text())
    meta.update(global_residency_budget_bytes=cap*1024**2 if cap else None,
         experiment_mode='AUTOMATIC_RESIDENCY_BUDGET_PROTOTYPE' if cap else 'DEFAULT_DISABLED',
         budget_scope='cross-process large VMM handles per physical GPU; context and small native allocations excluded')
    h.save_json(path/'metadata.json',meta)
    if result['status']!='PASS':raise RuntimeError('Pilot failed; stopped: '+str(path))
    all_events=[]
    for line in (path/'daemon.trace.log').read_text().splitlines():
        if 'NIXIE_EVENT ' in line:
            record=json.loads(line.split('NIXIE_EVENT ',1)[1])
            all_events.append(record)
    events=[e for e in all_events if e.get('event_type')=='migration_end']
    cancelled=[e for e in all_events if e.get('event_type')=='migration_cancelled']
    admitted=[e for e in all_events if e.get('event_type')=='residency_admitted']
    successful=[e for e in events if e.get('success') is True and (e.get('bytes') or 0)>0]
    directions={e['source']+'->'+e['destination'] for e in successful}
    samples=[json.loads(x) for x in (path/'samples.jsonl').read_text().splitlines()]
    resident=[]
    for sample in samples:
        proc=sample.get('nixie_process_json') or []
        resident.append(sum(a['on_gpu_size'] for p in proc for a in p['allocations']))
    result['automatic_migration']=dict(successful_buffer_operations=len(successful),
        bytes_by_direction={d:sum(e['bytes'] for e in successful if e['source']+'->'+e['destination']==d) for d in directions},
        failed_copy_events=[e for e in events if e.get('success') is False],
        max_sampled_managed_resident_bytes=max(resident) if resident else None,
        osr_logical=256/cap if cap else None,manual_prefetch_commands=0,
        all_events_prototype_labelled=all(e.get('experiment_mode')=='RESIDENCY_BUDGET_PROTOTYPE' for e in successful))
    completed={t['pid']:t['monotonic_ns'] for t in result['task_results']}
    allowed_cancellations=all(e.get('pid') in completed and e['monotonic_ns']>=completed[e['pid']] for e in cancelled)
    result['automatic_migration'].update(
        teardown_cancelled_operations=len(cancelled),
        cancellations_only_after_workload_complete=allowed_cancellations,
        admission_checks=len(admitted),
        max_coherent_admitted_bytes=max((e['bytes']+e.get('pending_bytes',0) for e in admitted),default=None),
        process_status_sampling_atomic=False)
    if cap is not None and cap<256 and not {'gpu->shm','shm->gpu'}.issubset(directions):
        result['status']='FAIL';result['errors'].append('Positive automatic D2H and H2D both required')
    if result['automatic_migration']['failed_copy_events']:
        result['status']='FAIL';result['errors'].append('Failed copy events')
    if cap and admitted and any(e['bytes']+e.get('pending_bytes',0)>cap*1024**2 for e in admitted):
        result['status']='FAIL';result['errors'].append('Coherent admission exceeded budget')
    if not allowed_cancellations:
        result['status']='FAIL';result['errors'].append('Cancellation before workload completion')
    for task in tasks:
        log=(path/f'task{task}.log').read_text()
        if 'panicked at ' in log or 'CUDA error from ' in log:
            result['status']='FAIL';result['errors'].append(f'Task{task} background CUDA error/panic')
    h.save_json(path/'results.json',result)
    h.command(path,'parser-automatic',[sys.executable,str(h.SCRIPTS/'parser.py'),'--run-dir',str(path)])
    h.mirror(path)
    print('AUTOMATIC_CHECK='+json.dumps(result['automatic_migration']),flush=True)
    if result['status']!='PASS':raise RuntimeError('Automatic evidence gate failed: '+str(path))
    return path,result

if __name__=='__main__':
    start()
    case('new-default-regression',seconds=4,mode='correctness')
    start(512)
    case('auto-cap512-low-pressure',cap=512,seconds=8)
    start(224)
    case('auto-cap224-pressure',cap=224,seconds=20)
    print('AUTOMATIC_PILOT_COMPLETE',flush=True)
