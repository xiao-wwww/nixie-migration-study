"""Read small E5 timing artifacts into descriptive, explicitly paired results.

This extractor does not run applications, audit numerics, authorize experiments,
read logits, or infer results for absent cases. Run after GPU work is idle.
"""
import argparse
import hashlib
import json
import os
from pathlib import Path
import statistics

MS=1_000_000
STRATEGIES=('wait','global','local')

METHOD={
 'clock':'All intervals use same-case host monotonic nanoseconds; no cross-case absolute subtraction.',
 'A_response':'done_ns minus scheduled_ns (includes publisher lateness); emitted-origin response is also retained.',
 'A_TTFT':'first token output_verify_end_ns minus scheduled_ns; includes full-logit verification. Emitted-origin TTFT is also retained.',
 'A_queue':'service_start_ns minus emitted_ns; no verification costs are subtracted.',
 'C_effective_work':'First completed optimizer update step_end_ns, not GPU permission, CUDA initialization, or step launch.',
 'C_arrival_origin':'Externally scheduled C arrival; emitted-origin delays are retained separately.',
 'B_hold':'Host cooperative checkpoint hold plus epoch-to-work-permission; backend quiescence-to-resume reported separately. B training_span covers post-permission 63 updates; pre-epoch first update is excluded.',
 'completion':'Common epoch to last application compute_end; then actual reaped worker exit and independent validation end separately. Controller completion includes cleanup.',
 'migration':'Audited copy_begin/copy_end host RPC envelope and actual A pending intervals; not hardware DMA concurrency.',
 'pairing':'Same plan, phase, arrival and repeat; complete PASS triplets only for paired deltas. Original denominator and all failures remain.',
 'statistics':'Per-case mean/max and cross-repeat descriptive mean/min/max; no stable P95/P99 or significance claim.',
 'authority':'Reads existing explicitly named whole audit; creates no new gate or experimental authorization.'}


def sha(path):return hashlib.sha256(Path(path).read_bytes()).hexdigest()
def local(path):
    value=str(path)
    if os.name=='nt' and value.startswith('/mnt/') and len(value)>7 and value[6]=='/':
        return Path(value[5].upper()+':/'+value[7:])
    return Path(value)
def stats(values):
    values=[x for x in values if isinstance(x,(int,float))]
    return dict(n=len(values),mean=statistics.mean(values),min=min(values),max=max(values)) if values else dict(n=0,mean=None,min=None,max=None)


class ReadCase:
    def __init__(self,root):self.root=Path(root).resolve();self.inputs={};self.issues=[]
    def read(self,name,lines=False,optional=False):
        path=(self.root/name).resolve()
        if not path.is_relative_to(self.root):raise ValueError('Case path escaped')
        if not path.exists():
            if not optional:self.issues.append('MISSING: '+name)
            return [] if lines else None
        raw=path.read_bytes();self.inputs[name]=hashlib.sha256(raw).hexdigest()
        try:
            text=raw.decode('utf-8-sig')
            return [json.loads(x) for x in text.splitlines() if x.strip()] if lines else json.loads(text)
        except (ValueError,UnicodeError) as exc:
            self.issues.append('MALFORMED: '+name+': '+str(exc));return [] if lines else None
    def delta(self,end,start,label):
        if type(end) is not int or type(start) is not int or end<start:
            self.issues.append('MISSING_OR_REVERSED_TIME: '+label);return None
        return (end-start)/MS


def extract_case(cell,whole_name):
    root=local(cell.get('mirror_root',cell['root']));a=ReadCase(root)
    row={key:cell.get(key) for key in ('case_id','ordinal','repeat','arrival','strategy','triplet_id')}
    row.update(root=str(root),state='UNEXECUTED',execution_status=None,audit_status=None,metrics={},timelines={},issues=a.issues,inputs_sha256=a.inputs)
    if not root.exists():return row
    row['state']='ATTEMPTED';d=a.read('design.json');completion=a.read('completion.json')
    row['execution_status']=(completion or {}).get('status');row['cleanup_status']=(completion or {}).get('cleanup',{}).get('status')
    audit=a.read(whole_name,optional=True);row['audit_status']=(audit or {}).get('status','NOT_AVAILABLE')
    row['phase']=(d or {}).get('phase')
    if d:
        for name,actual in [('repeat',d.get('repeat')),('arrival',d.get('A',{}).get('arrival')),('strategy',d.get('strategy'))]:
            if row[name]!=actual:a.issues.append('PLAN_CASE_MISMATCH: '+name)
    row['state']='PASS' if row['audit_status']=='PASS' and not a.issues else 'FAIL' if row['execution_status']=='FAIL' or row['audit_status']=='FAIL' else 'NOT_COVERED' if row['audit_status']=='NOT_COVERED' else 'INCOMPLETE'
    if not d or not completion:return row
    epoch_record=a.read('measure-go.json',optional=True)
    if not epoch_record:
        if row['state']=='PASS':row['state']='INCOMPLETE_MEASUREMENTS';a.issues.append('MISSING: measure-go.json')
        return row
    epoch=epoch_record['epoch_ns'];m=row['metrics'];timeline=row['timelines'];timeline['epoch_ns']=epoch
    requests=a.read('A/requests.jsonl',lines=True,optional=True)
    response=[];response_emitted=[];ttft=[];ttft_emitted=[];queue=[];request_rows=[]
    for request in requests:
        try:
            first=request['token_records'][0]['output_verify_end_ns']
            one=dict(request_id=request['request_id'],scheduled_ns=request['scheduled_ns'],emitted_ns=request['emitted_ns'],service_start_ns=request['service_start_ns'],done_ns=request['done_ns'])
            for key,end,start,values in [
                ('response_scheduled_ms',request['done_ns'],request['scheduled_ns'],response),
                ('response_emitted_ms',request['done_ns'],request['emitted_ns'],response_emitted),
                ('TTFT_verified_scheduled_ms',first,request['scheduled_ns'],ttft),
                ('TTFT_verified_emitted_ms',first,request['emitted_ns'],ttft_emitted),
                ('queue_emitted_ms',request['service_start_ns'],request['emitted_ns'],queue)]:
                one[key]=a.delta(end,start,'A.'+key);values.append(one[key])
            request_rows.append(one)
        except (KeyError,IndexError,TypeError) as exc:a.issues.append('A_REQUEST_INCOMPLETE: '+str(exc))
    row['A_requests']=request_rows;m['A_completed_requests']=len(requests)
    if len(requests)!=48 or len({x.get('request_id') for x in requests})!=48:a.issues.append('A_COMPLETE_48_NOT_OBSERVED')
    for label,values in [('response_scheduled',response),('response_emitted',response_emitted),('TTFT_verified_scheduled',ttft),('TTFT_verified_emitted',ttft_emitted),('queue_emitted',queue)]:
        summary=stats(values)
        for statistic in ('mean','max'):m['A_'+label+'_'+statistic+'_ms']=summary[statistic]
    results={};exits={};validation_ends=[]
    for role in ('A','B','C'):
        result=a.read(role+'/result.json');results[role]=result or {}
        exited=a.read('exits/'+role+'.json');exits[role]=exited or {}
        timing=a.read('numerical-audits/'+role+'.timing.json')
        if result:
            timeline[role+'_compute_end_ns']=result.get('compute_end_ns')
            m[role+'_compute_end_from_epoch_ms']=a.delta(result.get('compute_end_ns'),epoch,role+' compute epoch')
            if role!='A':
                m[role+'_worker_validation_ms']=a.delta(result.get('validation_end_ns'),result.get('validation_begin_ns'),role+' validation')
                m[role+'_training_span_ms']=a.delta(result.get('compute_end_ns'),result.get('training_begin_ns'),role+' training')
            m[role+'_compute_end_to_worker_result_ms']=a.delta(result.get('result_written_ns'),result.get('compute_end_ns'),role+' result delay')
        if exited:
            end=exited.get('child_reaped_observed_ns');timeline[role+'_exit_reaped_ns']=end
            m[role+'_exit_from_epoch_ms']=a.delta(end,epoch,role+' exit epoch')
            if result:m[role+'_compute_end_to_real_exit_observed_ms']=a.delta(end,result.get('compute_end_ns'),role+' exit delay')
        if timing:
            m[role+'_independent_validation_ms']=a.delta(timing.get('end_ns'),timing.get('start_ns'),role+' independent validation')
            validation_ends.append(timing.get('end_ns'))
    arrival=a.read('C-arrival.json');permission=a.read('C.gpu-allow.json');admission=a.read('C/gpu-admission-observed.json')
    c_steps=a.read('C/steps.jsonl',lines=True);b_steps=a.read('B/steps.jsonl',lines=True)
    first_c=next((x for x in c_steps if x.get('step')==1),{})
    if arrival:
        timeline['C_scheduled_ns']=arrival.get('scheduled_ns');timeline['C_emitted_ns']=arrival.get('emitted_ns')
        m['C_emission_lateness_ms']=a.delta(arrival.get('emitted_ns'),arrival.get('scheduled_ns'),'C publication')
        endpoints=dict(controller_permission=(permission or {}).get('monotonic_ns'),worker_admission=(admission or {}).get('admission_ns'),first_step_start=first_c.get('step_start_ns'),first_effective_step_complete=first_c.get('step_end_ns'),compute_end=results['C'].get('compute_end_ns'),real_exit_observed=exits['C'].get('child_reaped_observed_ns'))
        for name,end in endpoints.items():
            timeline['C_'+name+'_ns']=end
            for origin in ('scheduled','emitted'):m['C_'+origin+'_to_'+name+'_ms']=a.delta(end,arrival.get(origin+'_ns'),'C '+origin+' '+name)
    hold_begin=a.read('B/host-hold-begin.json');hold_end=a.read('B/host-hold-end.json');b_permission=a.read('B.work-allow.json')
    if hold_begin and hold_end:
        begin=hold_begin.get('host_hold_begin_ns');end=hold_end.get('host_hold_end_ns')
        m['B_cooperative_hold_total_ms']=a.delta(end,begin,'B hold total')
        m['B_cooperative_hold_after_epoch_ms']=a.delta(end,max(begin,epoch),'B hold after epoch')
        timeline.update(B_host_hold_begin_ns=begin,B_host_hold_end_ns=end)
    if b_permission:m['B_work_permission_from_epoch_ms']=a.delta(b_permission.get('monotonic_ns'),epoch,'B permission epoch')
    post_warm=next((x for x in b_steps if x.get('step')==2),{})
    m['B_first_postwarm_step_complete_from_epoch_ms']=a.delta(post_warm.get('step_end_ns'),epoch,'B next step')
    compute_ends=[results[r].get('compute_end_ns') for r in ('A','B','C')];exit_ends=[exits[r].get('child_reaped_observed_ns') for r in ('A','B','C')]
    for name,ends in [('all_compute_complete',compute_ends),('all_worker_exits_observed',exit_ends),('all_independent_validation_complete',validation_ends)]:
        m[name+'_from_epoch_ms']=a.delta(max(ends),epoch,name) if len(ends)==3 and all(type(x) is int for x in ends) else None
    if all(type(x) is int for x in compute_ends+exit_ends):
        m['last_compute_to_last_worker_exit_ms']=a.delta(max(exit_ends),max(compute_ends),'last compute to last exit')
    if len(validation_ends)==3 and all(type(x) is int for x in exit_ends+validation_ends):
        m['last_worker_exit_to_last_validation_end_ms']=a.delta(max(validation_ends),max(exit_ends),'last exit to last validation')
    m['controller_complete_from_epoch_ms']=a.delta(completion.get('completed_monotonic_ns'),epoch,'controller completion')
    row['migration_windows']=[]
    transfers=(audit or {}).get('gates',{}).get('protocol',{}).get('details',{}).get('transfers',[])
    for transfer in transfers:
        begin=transfer['copy_begin']['monotonic_ns'];end=transfer['copy_end']['monotonic_ns']
        pending=[r['request_id'] for r in requests if r['emitted_ns']<end and r['done_ns']>begin]
        pauses={role:a.delta(resume['monotonic_ns'],transfer['quiescence_starts'][role]['monotonic_ns'],role+' per-transfer pause') for role,resume in transfer.get('resumes',{}).items() if role in transfer.get('quiescence_starts',{})}
        row['migration_windows'].append(dict(action=transfer['action'],source=transfer['source'],destination=transfer['destination'],host_rpc_begin_ns=begin,host_rpc_end_ns=end,host_rpc_duration_ms=a.delta(end,begin,'copy RPC'),actual_A_pending_request_ids=pending,role_quiescence_to_resume_ms=pauses,whole_B_bytes=transfer['copy_begin']['extra']['expected_bytes'],hardware_DMA_overlap='UNKNOWN'))
    outgoing=next((x for x in transfers if x['action']=='arrival'),None);incoming=next((x for x in transfers if x['action']=='restore_b'),None)
    if outgoing and incoming:
        bbegin=outgoing.get('quiescence_starts',{}).get('B',{}).get('monotonic_ns');bend=incoming.get('resumes',{}).get('B',{}).get('monotonic_ns')
        m['B_backend_quiescence_to_restore_resume_ms']=a.delta(bend,bbegin,'B backend pause')
    schedule=a.read('restore-schedule.json',optional=True)
    if schedule and schedule.get('additional_hold_spans_ns'):
        row['restore_added_hold_ms']={k:v/MS if v is not None else None for k,v in schedule['additional_hold_spans_ns'].items()}
    if row['state']=='PASS' and a.issues:row['state']='INCOMPLETE_MEASUREMENTS'
    return row


def summarize(plan_path,whole_name):
    plan_path=Path(plan_path);plan=json.loads(plan_path.read_text(encoding='utf-8-sig'));cells=plan['cases']
    if len({x['case_id'] for x in cells})!=len(cells):raise ValueError('Duplicate case IDs')
    cases=[extract_case(cell,whole_name) for cell in cells]
    groups=[];pairs=[]
    for arrival in ('steady','burst'):
        for strategy in STRATEGIES:
            selected=[x for x in cases if x['arrival']==arrival and x['strategy']==strategy];good=[x for x in selected if x['state']=='PASS']
            keys=sorted({k for x in good for k in x['metrics'] if k.endswith('_ms')})
            groups.append(dict(arrival=arrival,strategy=strategy,planned=len(selected),passed=len(good),metrics={key:stats([x['metrics'].get(key) for x in good]) for key in keys}))
        for repeat in sorted({x['repeat'] for x in cases if x['arrival']==arrival}):
            selected=[x for x in cases if x['arrival']==arrival and x['repeat']==repeat]
            by_strategy={x['strategy']:x for x in selected}
            complete=len(selected)==3 and set(by_strategy)==set(STRATEGIES) and all(x['state']=='PASS' for x in selected)
            pair=dict(arrival=arrival,repeat=repeat,status='COMPLETE_PASS_TRIPLET' if complete else 'INCOMPLETE_TRIPLET',case_states={x['case_id']:x['state'] for x in selected},deltas_vs_wait_ms={})
            if complete:
                for strategy in ('global','local'):
                    pair['deltas_vs_wait_ms'][strategy]={key:value-by_strategy['wait']['metrics'][key] for key,value in by_strategy[strategy]['metrics'].items() if key.endswith('_ms') and type(value) in (int,float) and type(by_strategy['wait']['metrics'].get(key)) in (int,float)}
            pairs.append(pair)
    return dict(schema='e5-descriptive-results-v1',status='DESCRIPTIVE_ONLY',plan_path=str(plan_path.resolve()),plan_sha256=sha(plan_path),extractor_sha256=sha(__file__),whole_audit_filename=whole_name,phase=plan.get('phase'),planned_cases=len(cases),case_state_counts={state:sum(x['state']==state for x in cases) for state in sorted({x['state'] for x in cases})},method=METHOD,cases=cases,groups=groups,paired_triplets=pairs,formal_authorization_changed=False)


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__);parser.add_argument('--plan',required=True);parser.add_argument('--output',required=True);parser.add_argument('--whole-audit',default='independent-cohort-audit-v10.json')
    args=parser.parse_args();output=Path(args.output)
    if output.exists():raise ValueError('Existing result preserved; select a new filename')
    result=summarize(args.plan,args.whole_audit)
    with output.open('x',encoding='utf-8') as stream:json.dump(result,stream,indent=2,ensure_ascii=False);stream.write('\n')
    print(json.dumps({key:result[key] for key in ('status','planned_cases','case_state_counts')}))
