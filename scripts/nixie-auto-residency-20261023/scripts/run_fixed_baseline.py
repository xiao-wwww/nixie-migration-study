"""Equal-input, fixed-iteration baseline; all cases retain complete integrity checks."""
from run_pilot import start,h
import json

def fixed(name,backend='nixie',tasks=(1,2),cap=None,iterations=300,poll_ms=10):
    arguments={task:['--iterations',str(iterations)] for task in tasks}
    path,result=h.run_case(name,backend=backend,tasks=tasks,mode='allocation',wss=128,
         seconds=45,hold=0,interval=.5,poll_ms=poll_ms,task_arguments=arguments)
    meta=json.loads((path/'metadata.json').read_text())
    meta.update(global_residency_budget_bytes=cap*1024**2 if cap else None,
                fixed_iterations_each=iterations,fixed_inputs=True,
                experiment_mode='AUTOMATIC_RESIDENCY_BUDGET_PROTOTYPE' if cap else 'DEFAULT_DISABLED')
    h.save_json(path/'metadata.json',meta)
    if result['status']!='PASS':raise RuntimeError('Fixed baseline failed: '+str(path))
    if any(t['iterations']!=iterations for t in result['task_results']):
        raise RuntimeError('Fixed iteration count mismatch')
    h.mirror(path)
    return path,result

if __name__=='__main__':
    start()
    for repeat in range(1,6):
        fixed(f'fixed-native-single-r{repeat}',backend='native',tasks=(1,))
        fixed(f'fixed-native-dual-r{repeat}',backend='native')
        fixed(f'fixed-default-nixie-dual-r{repeat}')
    for cap in (512,224):
        start(cap)
        for repeat in range(1,6):
            fixed(f'fixed-cap{cap}-dual-r{repeat}',cap=cap)
    print('FIXED_BASELINE_25_CASES_COMPLETE',flush=True)
