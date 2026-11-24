"""Interactive bursts plus a fixed-work batch job, with explicit priorities."""
from run_pilot import start,h
import json

def configure_priorities(folder,processes,result):
    for task in result['ready']:
        level='interactive' if task['task']==1 else 'batch'
        h.command(folder,f'priority-task{task["task"]}',[h.NIXIE,'priority','set','--pid',str(task['pid']),level])
    result['fixed_priorities']={'1':'interactive','2':'batch'}

def mixed(name,backend='nixie',cap=None):
    arguments={1:['--mode','mixed','--wss-mib','64','--iterations','20','--poll-ms','200'],
               2:['--mode','allocation','--wss-mib','128','--iterations','5000','--poll-ms','1']}
    folder,result=h.run_case(name,backend=backend,tasks=(1,2),mode='mixed',wss=128,
          seconds=60,hold=0,interval=.5,task_arguments=arguments,
          before_go=configure_priorities if backend=='nixie' else None)
    metadata=json.loads((folder/'metadata.json').read_text())
    metadata.update(global_residency_budget_bytes=cap*1024**2 if cap else None,
        mixed_fixed_inputs=True,task_specs={'1':{'wss_mib':64,'requests':20,'poll_ms':200},
                                          '2':{'wss_mib':128,'iterations':5000,'poll_ms':1}},
        experiment_mode='AUTOMATIC_RESIDENCY_BUDGET_PROTOTYPE' if cap else 'DEFAULT_DISABLED')
    h.save_json(folder/'metadata.json',metadata)
    h.mirror(folder)
    if result['status']!='PASS':raise RuntimeError('Mixed workload failed: '+str(folder))
    if [t['iterations'] for t in result['task_results']]!=[20,5000]:
        raise RuntimeError('Mixed fixed work mismatch')

if __name__=='__main__':
    for cap,backend,label in [(None,'native','native'),(None,'nixie','default'),
                              (512,'nixie','cap512'),(224,'nixie','cap224')]:
        start(cap)
        for repeat in range(1,4):
            mixed(f'mixed-{label}-r{repeat}',backend,cap)
    print('MIXED_PRIORITY_12_CASES_COMPLETE',flush=True)
