"""Read-only mixed-cohort validation using original three-process evidence."""
import argparse
import hashlib
import json
import math
from pathlib import Path

from validate_capacity import (compare_numerical, digest, json_rows, load,
                               resource_evidence, solo_catalog, storage_inventory)


def llm_outputs(value):
    return {r['request_id']:(r['prompt_id'],r['generated_token_ids'],r['full_logits_sha256_each_token'])
            for r in value['requests']}


def percentile(values, quantile):
    if not values: return None
    values=sorted(values); index=(len(values)-1)*quantile
    low=int(index); high=min(low+1,len(values)-1)
    return values[low]+(values[high]-values[low])*(index-low)


def foreground_checks(value, rows, arrivals, design, epoch, expected_requests):
    errors=[]; requests=value.get('requests',[])
    expected=list(range(expected_requests))
    if len(design)!=expected_requests or [r.get('request_id') for r in design]!=expected:
        errors.append('frozen arrival design denominator mismatch')
    if value.get('success') is not True or value.get('completed')!=expected_requests:
        errors.append('foreground completion denominator mismatch')
    if [r.get('request_id') for r in arrivals]!=expected or [r.get('request_id') for r in requests]!=expected:
        errors.append('missing, duplicate or reordered foreground arrivals/results')
    if [r for r in rows if r.get('event')=='request_done']!=requests:
        errors.append('raw request_done events differ from result file')
    if [r for r in rows if r.get('event')=='complete']!=[value]:
        errors.append('missing exact foreground complete event')
    for planned, arrival, result in zip(design,arrivals,requests):
        scheduled=epoch+planned['offset_ns']
        if (arrival.get('scheduled_ns')!=scheduled or arrival.get('arrival_ns')!=scheduled
                or arrival.get('prompt_id')!=planned['prompt_id']
                or any(result.get(k)!=v for k,v in arrival.items())):
            errors.append('external arrival or prompt changed between design and completion')
        stamps=result.get('token_timestamps_ns',[])
        hashes=result.get('full_logits_sha256_each_token',[])
        tokens=result.get('generated_token_ids',[])
        if (len(stamps)!=16 or len(hashes)!=16 or len(tokens)!=16 or result.get('output_tokens')!=16
                or any(not isinstance(x,str) or len(x)!=64 for x in hashes)):
            errors.append('full 16-token numerical/clock evidence missing'); continue
        sequence=[arrival.get('arrival_ns'),arrival.get('emitted_ns'),result.get('service_start_ns'),*stamps,result.get('done_ns')]
        if any(type(v) is not int for v in sequence) or sequence!=sorted(sequence):
            errors.append('foreground arrival/publication/service/token chronology invalid'); continue
        computed=dict(ttft_ms=(stamps[0]-scheduled)/1e6,tpot_ms=(stamps[-1]-stamps[0])/15e6,
                      e2e_ms=(result['done_ns']-scheduled)/1e6,queue_ms=(result['service_start_ns']-scheduled)/1e6)
        if any(type(result.get(k)) not in (int,float) or not math.isclose(result[k],v,rel_tol=1e-12,abs_tol=1e-9) for k,v in computed.items()):
            errors.append('foreground reported latency differs from raw clocks')
    metrics={name:{'p50':percentile([r[name] for r in requests],.5),
                   'p95':percentile([r[name] for r in requests],.95)}
             for name in ['ttft_ms','tpot_ms','e2e_ms','queue_ms'] if all(name in r for r in requests)}
    return dict(status='FAIL' if errors else 'PASS',errors=sorted(set(errors)),requests=len(requests),latency_ms=metrics,
                quantile_method='linear interpolation; small pilot sample, no stable P99 claim')


def validate(folder, solo_root, llm_solo_root, require_migration=False):
    folder=Path(folder); meta=load(folder/'metadata.json'); result=load(folder/'results.json')
    errors=[]; missing=[]; receipts=[digest(folder/'metadata.json'),digest(folder/'results.json')]
    report=dict(schema='mixed-capacity-v1',run_id=folder.name,errors=errors,missing_evidence=missing,input_files=receipts,
                source_status=result.get('status'),training={})
    if result.get('status')=='NOT_RUN_SAFETY':
        valid=(meta.get('preflight',{}).get('admit') is False
               and result.get('rejected_training_requests')==meta['jobs']
               and result.get('rejected_llm_requests')==meta['requests'])
        report.update(status='NOT_RUN_SAFETY' if valid else 'FAIL',interpretation='Prelaunch refusal, not measured OOM or correctness success')
        return report
    if result.get('status')!='PASS': errors.append('source run failed; no failed evidence is retired')
    expected={f'train{i}' for i in range(meta['jobs'])}
    if set(result.get('workers',{}))!=expected or set(result.get('exit_codes',{}))!=expected:
        errors.append('training worker/exit denominator mismatch')
    if set(meta.get('external_arrivals',{}))!=expected:
        errors.append('training external arrival denominator mismatch')
    report['resources']=resource_evidence(folder,meta,result); errors.extend(report['resources']['errors'])
    if not result.get('llm'):
        missing.append('original foreground completion missing'); report['status']='FAIL' if errors else 'INCONCLUSIVE'; return report
    design=load(folder/'arrival-design.json'); arrivals=json_rows(folder/'arrivals.jsonl')
    if hashlib.sha256(json.dumps(design,sort_keys=True).encode()).hexdigest()!=meta['arrival_trace_sha256']:
        errors.append('frozen arrival design hash mismatch')
    llm=result['llm']; llm_rows=json_rows(folder/'llm.log')
    if load(folder/'llm.result.json')!=llm or result.get('llm_exit_code')!=0:
        errors.append('foreground raw result or real exit code mismatch')
    expected_exits=dict(result.get('exit_codes',{}),llm=result.get('llm_exit_code'))
    if result.get('all_exit_codes')!=expected_exits:
        errors.append('all-process exit code ledger differs from workload-specific codes')
    report['foreground']=foreground_checks(llm,llm_rows,arrivals,design,meta['arrival_ns'],meta['requests'])
    errors.extend(report['foreground']['errors'])
    receipts.extend(digest(folder/name) for name in ['arrival-design.json','arrivals.jsonl','llm.log','llm.result.json','samples.jsonl','launch-commands.jsonl'])
    references=[]
    for ref in sorted(Path(llm_solo_root).iterdir()):
        if not (ref/'metadata.json').is_file() or not (ref/'results.json').is_file(): continue
        rm,rr=load(ref/'metadata.json'),load(ref/'results.json')
        if (rm.get('policy')=='native-llm-solo' and rm.get('backend')=='native' and rm.get('jobs')==0 and rr.get('status')=='PASS'
                and all(rm.get(k)==meta.get(k) for k in ['seed','requests','arrival_trace_sha256','llm_worker_sha256','model_manifest'])):
            references.append((ref,rr))
    if not references: missing.append('matching native foreground solo reference missing')
    for ref,rr in references:
        raw=load(ref/'llm.result.json')
        if rr.get('llm_exit_code')!=0 or raw!=rr.get('llm') or llm_outputs(raw)!=llm_outputs(llm):
            errors.append('foreground token/full-logit sequence differs from raw successful Native solo '+str(ref))
        receipts.extend(digest(ref/name) for name in ['metadata.json','results.json','llm.result.json'])
    report['foreground']['reference_paths']=[str(r[0]) for r in references]
    launches={}
    for launch in json_rows(folder/'launch-commands.jsonl'):
        if launch['job'] in launches: errors.append('duplicate job launch')
        launches[launch['job']]=launch
    catalog=solo_catalog(solo_root); task_records={llm['pid']:llm_rows}; completions={llm['pid']:llm}
    intervals=[]; training_end=[]
    for index in range(meta['jobs']):
        job=f'train{index}'
        if job not in result.get('workers',{}): continue
        value=result['workers'][job]; rows=json_rows(folder/(job+'.log')); losses=load(folder/(job+'.losses.json'))
        job_errors=[]
        if load(folder/(job+'.result.json'))!=value or result['exit_codes'][job]!=0 or value.get('success') is not True:
            job_errors.append('raw training result or successful exit mismatch')
        if [r for r in rows if r.get('event')=='complete']!=[value]: job_errors.append('exact original training complete missing')
        for key,wanted in dict(seed=meta['seed']+index,width=meta['width'],batch=meta['batch'],steps=meta['steps'],effective_samples=meta['steps']*meta['batch']).items():
            if value.get(key)!=wanted: job_errors.append('training '+key+' differs from requested workload')
        steps=[r for r in rows if r.get('event')=='optimizer_step']
        if ([r.get('step') for r in steps]!=list(range(1,meta['steps']+1)) or [r.get('loss') for r in steps]!=losses
                or [r.get('samples') for r in steps]!=[(i+1)*meta['batch'] for i in range(meta['steps'])]):
            job_errors.append('training step/whole-loss/effective-sample evidence differs')
        job_errors.extend(compare_numerical(value,value,losses,losses)['errors'])
        key=(value.get('seed'),value.get('width'),value.get('batch'),value.get('steps'),meta['worker_sha256'])
        refs=catalog.get(key,[])
        if not refs: missing.append(job+': matching native training solo reference missing')
        for ref,refjob,refvalue,refresult,refmeta in refs:
            refloss=load(ref/(refjob+'.losses.json')); raw=load(ref/(refjob+'.result.json'))
            if refresult.get('exit_codes',{}).get(refjob)!=0 or raw!=refvalue:
                job_errors.append('solo reference raw result/exit mismatch')
            job_errors.extend(compare_numerical(raw,value,refloss,losses)['errors'])
            receipts.extend(digest(ref/name) for name in ['metadata.json','results.json',refjob+'.result.json',refjob+'.losses.json'])
        inventory=storage_inventory(rows,meta['width']); job_errors.extend(inventory['errors'])
        launch=launches.get(job,{}); arrival=meta['external_arrivals'].get(job); admitted=launch.get('admission_ns')
        clocks=[arrival,admitted,value.get('start_ns'),value.get('end_ns'),value.get('monotonic_ns')]
        timings={}
        if any(type(x) is not int for x in clocks) or clocks!=sorted(clocks) or arrival!=meta['arrival_ns'] or launch.get('arrival_ns')!=arrival:
            job_errors.append('training coldstart/queue chronology or common arrival invalid')
        else:
            timings=dict(queue_ms=(admitted-arrival)/1e6,coldstart_staging_ms=(value['start_ns']-admitted)/1e6,
                         training_ms=(value['end_ns']-value['start_ns'])/1e6,e2e_ms=(value['monotonic_ns']-arrival)/1e6)
        if inventory['status']=='PASS': intervals.append((inventory['manifest_ns'],value['monotonic_ns'],inventory['unique_storage_bytes']))
        training_end.append(value['monotonic_ns'])
        task_records[value['pid']]=rows; completions[value['pid']]=value
        report['training'][job]=dict(status='FAIL' if job_errors else 'PASS',errors=job_errors,timings=timings,
                                    state_inventory=inventory,reference_paths=[str(r[0]) for r in refs],
                                    max_no_progress_ms=value.get('max_no_progress_ms'),samples_per_s=value.get('samples_per_s'))
        errors.extend(job+': '+e for e in job_errors)
        receipts.extend(digest(folder/(job+suffix)) for suffix in ['.log','.result.json','.losses.json'])
    if len(task_records)!=1+len(result.get('workers',{})): errors.append('PID collision across workloads')
    ready=load(folder/'llm.ready.json')
    report['foreground']['observed_ready_to_complete_ns']=[ready['monotonic_ns'],llm['monotonic_ns']]
    if intervals:
        left=max([ready['monotonic_ns']]+[x[0] for x in intervals]); right=min([llm['monotonic_ns']]+[x[1] for x in intervals])
        report['joint_state']=dict(all_three_observed_lifetimes_overlap=left<right and len(intervals)==2,
            overlap_ns=max(0,right-left),recorded_training_state_bytes=sum(x[2] for x in intervals),
            scope='Logical lifetime only; device overlap and physical overcommit remain separate')
        if meta['backend']=='nixie' and (len(intervals)!=2 or left>=right): missing.append('no observed foreground plus two complete training states lifetime overlap')
    report['application_makespan_s']=(max(v['monotonic_ns'] for v in completions.values())-meta['arrival_ns'])/1e9
    if meta['policy']=='native-admission' and len(training_end)==2:
        if launches['train1']['admission_ns']<result['workers']['train0']['monotonic_ns']:
            errors.append('Native FIFO admission started train1 before train0 completed')
    if meta['backend']=='nixie' and len(completions)==3:
        from validate_hybrid import read_events
        from validate_terminal_d2h import validate_protocol_with_terminal_cancellation
        from validate_cublas_trace import validate as strict_validate
        from validate_shutdown_cancellation import validate_shutdown_cancellations
        from validate_storage_terminal import validate_storage_with_terminal_cancellation
        daemon=folder/'daemon.trace.log'; events=read_events(daemon)
        logs=['llm.log','train0.log','train1.log']
        strict=strict_validate(folder,log_names=logs,require_quiescence=True)
        calls=validate_shutdown_cancellations(folder,log_names=logs+[daemon.name],require_quiescence=True,
            exit_codes_by_pid={llm['pid']:result['llm_exit_code'],**{v['pid']:result['exit_codes'][j] for j,v in result['workers'].items()}})
        approved=set(calls['strict_report']['errors'])-set(calls['errors'])
        calls['errors']=sorted((set(strict['errors'])-approved)|set(calls['errors']))
        if calls['errors']: calls['status']='FAIL'
        protocol=validate_protocol_with_terminal_cancellation(daemon_events=events,task_records_by_pid=task_records,completed_by_pid=completions,
            exit_codes_by_pid={llm['pid']:result['llm_exit_code'],**{v['pid']:result['exit_codes'][j] for j,v in result['workers'].items()}},
            backend='nixie',budget_bytes=meta['managed_budget_bytes'],max_active=meta['daemon']['hybrid_max_active'],
            measurement_start_ns=meta['warmup_start_ns'],measurement_end_ns=max(v['monotonic_ns'] for v in completions.values()),
            require_migration=require_migration,require_migration_pids=[v['pid'] for v in result['workers'].values()] if require_migration else [])
        storage=validate_storage_with_terminal_cancellation(task_records,events,
            exit_codes_by_pid={llm['pid']:result['llm_exit_code'],**{v['pid']:result['exit_codes'][j] for j,v in result['workers'].items()}})
        report['raw_storage_strict']=storage['strict_report']
        report.update(cuBLAS_strict=strict,cuBLAS=calls,protocol=protocol,raw_storage=storage)
        for label,check in [('cuBLAS',calls),('protocol',protocol)]:
            if check['status']!='PASS': errors.extend(label+': '+e for e in check.get('errors',[]) or [check['status']])
        if storage['status']=='FAIL': errors.extend('raw_storage: '+e for e in storage['errors'])
        receipts.append(digest(daemon))
    elif meta['backend']=='nixie': missing.append('all three original completions required for protocol audit')
    report['status']='FAIL' if errors else 'INCONCLUSIVE' if missing else 'PASS'
    report['scope']='Exact workload, all loss/state/token hashes, sampled safety, clock/fairness and three-process protocol. No automatic hard-capacity/performance/SM-concurrency claim.'
    return report


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('run_dir',type=Path); parser.add_argument('--solo-root',required=True,type=Path)
    parser.add_argument('--llm-solo-root',required=True,type=Path); parser.add_argument('--require-migration',action='store_true')
    parser.add_argument('--output',required=True,type=Path); args=parser.parse_args()
    report=validate(args.run_dir,args.solo_root,args.llm_solo_root,args.require_migration)
    with args.output.open('x') as handle: json.dump(report,handle,indent=2)
    print(json.dumps(dict(status=report['status'],errors=report['errors'],missing_evidence=report['missing_evidence'])))
    raise SystemExit({'PASS':0,'NOT_RUN_SAFETY':0,'FAIL':1,'INCONCLUSIVE':2}[report['status']])
