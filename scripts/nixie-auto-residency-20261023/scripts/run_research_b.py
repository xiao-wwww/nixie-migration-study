"""Matched fixed-quantum Research B pilot. Freeze design before collecting data."""
from run_pilot import start,case,h
import json
import random

POLICIES=['original','fifo','bytes','allocation','allocation-no-aging']
DESIGN=dict(status='PREDECLARED_PILOT',cohort='v2-cleanup-guard',policies=POLICIES,repeats=3,quantum_ms=250,
    aging_max_wait_ms=1500,aging_slope_ms_per_second=20,
    cap_mib=224,logical_wss_mib_each=96,tasks=3,iterations_each=400,poll_ms=5,
    input_rotation='many-small task = repeat (1,2,3); other tasks few-large',
    seed=29813,model_frozen_from='13 earlier diagnostic runs; no runtime refit',
    model_target='incoming H2D sum of service times, proxy excludes outgoing eviction and extra tier hops',
    controls='All experimental policies share a 250ms cooldown, resource budget and fixed inputs; original policy keeps its original cooldown.',
    limits='Scheduling bound requires responsive CUDA/RPC; measured waits are reported without treating configured bound as guaranteed.')

def priorities(folder,processes,result):
    for ready in result['ready']:
        h.command(folder,f'priority-task{ready["task"]}',[h.NIXIE,'priority','set','--pid',str(ready['pid']),'interactive'])
    result['fixed_priorities']={str(r['task']):'interactive' for r in result['ready']}

def validate(folder,result):
    complete={r['pid']:r['monotonic_ns'] for r in result['task_results'] if r and r.get('success')}
    events=[]
    for line in (folder/'daemon.trace.log').read_text().splitlines():
        if 'NIXIE_EVENT ' in line:events.append(json.loads(line.split('NIXIE_EVENT ',1)[1]))
    for event in events:
        if event.get('event_type')=='migration_end' and event.get('success') is False:
            result['errors'].append('Failed migration operation')
        if event.get('event_type')=='migration_cancelled' and (event['pid'] not in complete or event['monotonic_ns']<complete[event['pid']]):
            result['errors'].append('Cancellation before workload complete')
        if event.get('event_type')=='residency_admitted' and event['bytes']+event.get('pending_bytes',0)>event['budget_bytes']:
            result['errors'].append('Coherent budget violation')
    for task in (1,2,3):
        text=(folder/f'task{task}.log').read_text()
        if 'panicked at ' in text or 'CUDA error from ' in text:result['errors'].append('Background child panic/CUDA error')
    if [r['iterations'] for r in result['task_results']]!=[400,400,400]:result['errors'].append('Fixed-work mismatch')
    if result['errors']:result['status']='FAIL'
    h.save_json(folder/'results.json',result);h.mirror(folder)
    if result['status']!='PASS':raise RuntimeError('Research B evidence gate failed: '+str(folder))

if __name__=='__main__':
    h.ENV.pop('NIXIE_RESEARCH_SCHEDULER',None)
    start();case('research-b-disabled-regression',seconds=3,mode='correctness')
    design_path=h.ROOT/'research-b';design_path.mkdir(exist_ok=True)
    order=[];rng=random.Random(DESIGN['seed'])
    for repeat in range(1,4):
        policies=POLICIES.copy();rng.shuffle(policies)
        order += [dict(repeat=repeat,policy=policy) for policy in policies]
    DESIGN['execution_order']=order
    h.save_json(design_path/'design-v2.json',DESIGN);h.mirror(design_path)
    for item in order:
        policy=item['policy'];repeat=item['repeat']
        if policy=='original':h.ENV.pop('NIXIE_RESEARCH_SCHEDULER',None)
        else:h.ENV['NIXIE_RESEARCH_SCHEDULER']=policy
        config=start(224)
        config['research_scheduler']=None if policy=='original' else policy
        h.save_json(h.ROOT/'current-daemon.json',config)
        arguments={task:['--iterations','400','--poll-ms','5','--pattern',
                        'many-small' if task==repeat else 'few-large'] for task in (1,2,3)}
        folder,result=h.run_case(f'research-b-v2-{policy}-r{repeat}',tasks=(1,2,3),mode='allocation',
            wss=96,seconds=55,hold=0,interval=.5,task_arguments=arguments,before_go=priorities)
        meta=json.loads((folder/'metadata.json').read_text())
        meta.update(research_b=True,research_cohort=DESIGN['cohort'],research_policy=policy,repeat=repeat,many_small_task=repeat,
            global_residency_budget_bytes=224*1024**2,
            experiment_mode='RESEARCH_B_SCHEDULER_PROTOTYPE',research_design=DESIGN,
            task_specs={str(task):dict(wss_mib=96,iterations=400,poll_ms=5,pattern='many-small' if task==repeat else 'few-large') for task in (1,2,3)})
        h.save_json(folder/'metadata.json',meta)
        validate(folder,result)
        print('RESEARCH_B_PASS='+json.dumps(item),flush=True)
    print('RESEARCH_B_15_CASES_COMPLETE',flush=True)
