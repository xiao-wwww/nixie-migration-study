"""Untuned extension to six balanced repeats, plus matching native controls."""
from run_research_b import DESIGN,POLICIES,priorities,validate,start,h
import json
import random

def main():
    # Refuse concurrent experiment controllers, including the first 15-case pilot.
    completed=[]
    for folder in (h.ROOT/'runs').iterdir():
        if not (folder/'metadata.json').exists() or not (folder/'results.json').exists():continue
        meta=json.loads((folder/'metadata.json').read_text());result=json.loads((folder/'results.json').read_text())
        if meta.get('research_cohort')=='v2-cleanup-guard' and result['status']=='PASS':
            completed.append((meta['repeat'],meta['research_policy']))
    assert all((repeat,policy) in completed for repeat in (1,2,3) for policy in POLICIES), 'Pilot incomplete; do not overlap controllers'
    order=[];rng=random.Random(29814)
    for repeat in (4,5,6):
        choices=POLICIES.copy();rng.shuffle(choices)
        order.extend(dict(repeat=repeat,policy=policy) for policy in choices)
    extension=dict(status='PREDECLARED_UNTUNED_EXTENSION',N_total_each_policy=6,
        additional_order=order,native_control_repeats=6,seed=29814,
        changes='No model, quantum, aging, WSS, work, or driver changes; only additional balanced repeats.')
    h.save_json(h.ROOT/'research-b/design-extension.json',extension);h.mirror(h.ROOT/'research-b')
    for item in order:
        policy=item['policy'];repeat=item['repeat'];small=(repeat-1)%3+1
        if policy=='original':h.ENV.pop('NIXIE_RESEARCH_SCHEDULER',None)
        else:h.ENV['NIXIE_RESEARCH_SCHEDULER']=policy
        config=start(224);config['research_scheduler']=None if policy=='original' else policy
        h.save_json(h.ROOT/'current-daemon.json',config)
        args={task:['--iterations','400','--poll-ms','5','--pattern','many-small' if task==small else 'few-large'] for task in (1,2,3)}
        folder,result=h.run_case(f'research-b-v2-{policy}-r{repeat}',tasks=(1,2,3),mode='allocation',wss=96,
            seconds=55,hold=0,interval=.5,task_arguments=args,before_go=priorities)
        meta=json.loads((folder/'metadata.json').read_text())
        meta.update(research_b=True,research_cohort='v2-cleanup-guard',research_policy=policy,
            repeat=repeat,many_small_task=small,global_residency_budget_bytes=224*1024**2,
            experiment_mode='RESEARCH_B_SCHEDULER_PROTOTYPE',research_design=DESIGN,extension_design=extension)
        h.save_json(folder/'metadata.json',meta);validate(folder,result)
        print('EXTENSION_PASS='+json.dumps(item),flush=True)
    h.ENV.pop('NIXIE_RESEARCH_SCHEDULER',None);start()
    for repeat in range(1,7):
        small=(repeat-1)%3+1
        args={task:['--iterations','400','--poll-ms','5','--pattern','many-small' if task==small else 'few-large'] for task in (1,2,3)}
        folder,result=h.run_case(f'research-b-native-r{repeat}',backend='native',tasks=(1,2,3),mode='allocation',
            wss=96,seconds=55,hold=0,interval=.5,task_arguments=args)
        meta=json.loads((folder/'metadata.json').read_text())
        meta.update(research_b=True,research_cohort='v2-cleanup-guard',research_policy='native',
            repeat=repeat,many_small_task=small,experiment_mode='NATIVE_CONTROL',extension_design=extension)
        h.save_json(folder/'metadata.json',meta);validate(folder,result)
        print(f'NATIVE_CONTROL_PASS={repeat}',flush=True)
    print('RESEARCH_B_SIX_REPEATS_AND_NATIVE_COMPLETE',flush=True)

if __name__=='__main__':main()
