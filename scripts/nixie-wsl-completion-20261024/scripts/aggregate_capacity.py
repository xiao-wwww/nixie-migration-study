"""Read-only inventory and explicitly designed capacity summaries; never drops failures.

Design JSON: {"groups":[{"name":"...", "role":"screening|native|tuning|mixed|formal",
"runs":[{"run_id":"...", "validation":"independent-capacity-validation.json"}]}]}.
Without an explicit design this writes inventory only. It never chooses a newer
PASS report in place of an earlier failure, or pools tuning and formal trials.
"""
import argparse
from collections import Counter,defaultdict
import hashlib
import json
import math
from pathlib import Path
import statistics


def read(path): return json.loads(Path(path).read_text(encoding='utf-8-sig'))


def receipt(path):
    path=Path(path)
    return dict(path=str(path),bytes=path.stat().st_size,sha256=hashlib.sha256(path.read_bytes()).hexdigest())


def classify_family(folder,meta):
    if folder.parent.name=='mixed-capacity-runs': return 'mixed'
    policy=meta.get('policy','')
    if 'tuning' in policy or 'tune' in policy or 'tuning' in folder.name: return 'tuning-provisional'
    if 'screening' in policy or any(folder.glob('screening*validation*.json')): return 'screening-provisional'
    if policy.startswith('native') or meta.get('backend')=='native': return 'native-provisional'
    return 'unassigned'


def inventory(root):
    root=Path(root); rows=[]
    for family in ['capacity-runs','mixed-capacity-runs','cache-capacity-runs']:
        if not (root/family).exists(): continue
        for folder in sorted((root/family).iterdir()):
            if not folder.is_dir(): continue
            row=dict(run_id=folder.name,path=str(folder),run_family=family,metadata_present=False,
                     source_status='INCOMPLETE',validation_reports=[],input_files=[])
            meta={}; result={}
            for name,key in [('metadata.json','metadata'),('results.json','results')]:
                path=folder/name
                if path.exists():
                    row['input_files'].append(receipt(path))
                    try: value=read(path)
                    except Exception as exc: row[key+'_read_error']=repr(exc); continue
                    if key=='metadata': meta=value;row['metadata_present']=True
                    else: result=value
            monitor_path=folder/'monitor-identity.json';monitor=None
            if monitor_path.exists():
                row['input_files'].append(receipt(monitor_path))
                try:
                    monitor=read(monitor_path)
                    if not isinstance(monitor,dict) or not isinstance(monitor.get('cohort'),str):
                        raise ValueError('monitor identity needs a cohort')
                except Exception as exc:row['monitor_identity_error']=repr(exc);monitor=None
            row.update(provisional_family=classify_family(folder,meta),source_status=result.get('status','INCOMPLETE'),
                source_errors=result.get('errors',[]),policy=meta.get('policy'),backend=meta.get('backend'),
                width=meta.get('width'),steps=meta.get('steps'),batch=meta.get('batch'),jobs=meta.get('jobs'),seed=meta.get('seed'),
                requests=meta.get('requests'),arrival_trace_sha256=meta.get('arrival_trace_sha256'),
                arrival_pattern=meta.get('arrival_pattern'),interval_ms=meta.get('interval_ms'),
                worker_sha256=meta.get('worker_sha256'),llm_worker_sha256=meta.get('llm_worker_sha256'),
                runner_sha256=meta.get('runner_sha256'),sampler_sha256=meta.get('sampler_sha256'),
                monitor_identity=monitor,
                monitor_identity_sha256=hashlib.sha256(json.dumps(monitor,sort_keys=True).encode()).hexdigest() if monitor else None,
                build_identity_sha256=hashlib.sha256(json.dumps(meta.get('build'),sort_keys=True).encode()).hexdigest() if meta.get('build') else None,
                data_manifest=meta.get('data_manifest'),model_manifest=meta.get('model_manifest'),
                managed_budget_bytes=meta.get('managed_budget_bytes'),daemon=meta.get('daemon'),
                requested_training_jobs=meta.get('jobs'),completed_training_jobs=len(result.get('workers',{})),
                completed_llm_requests=result.get('llm',{}).get('completed',0),
                training_exit_codes=result.get('exit_codes',{}),llm_exit_code=result.get('llm_exit_code'),
                rejected_training_requests=result.get('rejected_requests',result.get('rejected_training_requests',0)),
                rejected_llm_requests=result.get('rejected_llm_requests',0),
                source_application_makespan_s=result.get('arrival_to_all_done_s'),
                controller_total_s=result.get('controller_total_s'),
                requested_sum_solo_pressure_proxy_bytes=(meta.get('requested_demand_bytes_each')*meta['jobs']
                    if meta.get('demand_is_measured') and type(meta.get('requested_demand_bytes_each')) is int and type(meta.get('jobs')) is int else None),
                safety_capacity_bytes=(meta['resources_before']['gpu_free_bytes']-meta['gpu_floor_bytes']
                    if 'resources_before' in meta and 'gpu_floor_bytes' in meta else None))
            # Retain every validation version. Explicit design selects a report
            # for summary; this discovery does not infer which report supersedes.
            for path in sorted(folder.glob('*.json')):
                if 'valid' not in path.name and 'independent' not in path.name: continue
                try: validation=read(path)
                except Exception as exc:
                    row['validation_reports'].append(dict(path=path.name,status='UNREADABLE',error=repr(exc)));continue
                if isinstance(validation,dict) and 'status' in validation:
                    row['validation_reports'].append(dict(path=path.name,status=validation['status'],
                        errors=validation.get('errors',[]),missing_evidence=validation.get('missing_evidence',[]),receipt=receipt(path)))
            rows.append(row)
    return rows


def metric_summary(values):
    values=[v for v in values if type(v) in (int,float) and math.isfinite(v)]
    if not values: return dict(n=0)
    return dict(n=len(values),median=statistics.median(values),mean=statistics.mean(values),minimum=min(values),maximum=max(values),
                inference='Descriptive completed-run values only; no CI, significance or stable tail claim')


def assemble(rows,design=None):
    report=dict(schema='capacity-inventory-v1',runs=rows,all_attempt_status_counts=dict(Counter(r['source_status'] for r in rows)),
        total_attempts=len(rows),groups=[],errors=[],scope='All runs retained, including failed/refused/incomplete. Logical state bytes, physical samples and sum-solo peak pressure are distinct.')
    by_id=defaultdict(list)
    for row in rows: by_id[row['run_id']].append(row)
    if design is None:
        report.update(mode='INVENTORY_ONLY',grouping='Filename families are provisional, never formal cohort assignment')
        return report
    report['mode']='EXPLICIT_DESIGN'; assigned=set()
    for group in design.get('groups',[]):
        if group.get('role') not in {'screening','native','tuning','mixed','formal','probe','control','feasibility'}:
            report['errors'].append('invalid group role '+str(group.get('name')));continue
        entries=[]; approved=[]; group_errors=[]
        for specification in group.get('runs',[]):
            run_id=specification.get('run_id'); matches=by_id.get(run_id,[])
            if len(matches)!=1:
                group_errors.append('run_id missing or nonunique: '+str(run_id));continue
            row=matches[0]; assigned.add(run_id)
            entry=dict(run_id=run_id,source_status=row['source_status'],validation=specification.get('validation'),eligible=False)
            path=Path(row['path'])/str(specification.get('validation',''))
            if not specification.get('validation') or not path.is_file():
                entry['reason']='No explicitly selected validation file'
            else:
                # A relative report must stay within the immutable run folder.
                if path.resolve().parent!=Path(row['path']).resolve():
                    group_errors.append('validation must be a filename within its run: '+run_id);entries.append(entry);continue
                validation=read(path);entry['validation_status']=validation.get('status');entry['validation_receipt']=receipt(path)
                identity_errors=[]
                expected_report=(specification.get('selected_validation_receipt') or {}).get('sha256')
                expected_summary_report=specification.get('validation_sha256')
                for expected in (expected_report,expected_summary_report):
                    if expected and expected!=entry['validation_receipt']['sha256']:
                        identity_errors.append('selected report bytes differ from frozen design receipt')
                expected_source=(specification.get('source_receipt') or {}).get('sha256')
                source_path=Path(row['path'])/'results.json'
                if expected_source:
                    entry['source_receipt_observed']=receipt(source_path)
                    if expected_source!=entry['source_receipt_observed']['sha256']:
                        identity_errors.append('source result bytes differ from frozen design receipt')
                        entry['current_source_status']=read(source_path).get('status')
                window_ok=True
                if group.get('requires_active_window_for_nixie') and row.get('policy') in {'temporal','hybrid'}:
                    window_path=Path(row['path'])/'active-request-state-window.json'
                    expected_window=(specification.get('active_window_receipt') or {}).get('sha256')
                    if not window_path.is_file() or not expected_window:
                        identity_errors.append('required active-window file or frozen receipt absent');window_ok=False
                    else:
                        entry['active_window_receipt_observed']=receipt(window_path)
                        entry['active_window_status']=read(window_path).get('status')
                        window_ok=entry['active_window_status']=='PASS'
                        if expected_window!=entry['active_window_receipt_observed']['sha256']:
                            identity_errors.append('active-window bytes differ from frozen design receipt')
                if identity_errors:
                    entry['identity_errors']=identity_errors
                    group_errors.extend(run_id+': '+error for error in identity_errors)
                monitor_ok=(not row.get('monitor_identity_error') and (not group.get('required_monitor_cohort')
                    or (row.get('monitor_identity') or {}).get('cohort')==group['required_monitor_cohort']))
                entry['source_and_selected_report_pass']=row['source_status']=='PASS' and validation.get('status')=='PASS'
                cohort_ok=((group.get('performance_summary_allowed') is True and group.get('cohort_status')=='PASS')
                    if group.get('required_monitor_cohort') else
                    (group.get('performance_summary_allowed',True) is True and group.get('cohort_status','PASS')=='PASS'))
                cohort_ok=cohort_ok and group.get('role')!='probe'
                if identity_errors:
                    entry['reason']='Frozen input receipt mismatch; preserve changed evidence but prohibit performance summary'
                elif not cohort_ok:
                    entry['reason']='Cohort completion gate does not permit performance summary; partial successful runs remain in the denominator'
                elif not monitor_ok:
                    entry['reason']='Missing, unreadable or mismatched required monitor identity; preserve run but do not pool timing'
                elif not window_ok:
                    entry['reason']='Foreground request service and both complete training states lack the required observed intersection'
                elif row['source_status']=='PASS' and validation.get('status')=='PASS':
                    entry['eligible']=True
                    workload=validation.get('workload',{})
                    entry['application_makespan_s']=validation.get('application_makespan_s',workload.get('application_makespan_s'))
                    entry['pressure']=validation.get('pressure')
                    joint=validation.get('joint_state',{})
                    entry['actual_recorded_training_state_bytes']=joint.get('live_recorded_state_bytes_sum',joint.get('recorded_training_state_bytes'))
                    entry['state_lifetime_overlap_ns']=joint.get('overlap_ns')
                    entry['sampled_resources']=validation.get('resources')
                    entry['foreground']=validation.get('foreground')
                    approved.append((row,entry))
                else: entry['reason']='Source and independently selected validation must both PASS; failed/censored run remains in group denominator'
            entries.append(entry)
        controls=group.get('control_only_rows',[])
        control_statuses=Counter((c.get('record') or {}).get('status','INCOMPLETE') for c in controls)
        attempt_count=group.get('attempted_summary_rows',len(group.get('runs',[]))+len(controls))
        if type(attempt_count) is not int or attempt_count!=len(group.get('runs',[]))+len(controls):
            group_errors.append('attempted summary count differs from located runs plus control-only attempts')
        if group_errors:
            approved=[]
            for entry in entries:
                if entry['eligible']:
                    entry['eligible']=False
                    entry['reason']='Cohort input-integrity error suppresses all partial performance, including otherwise valid runs'
        cells=defaultdict(list)
        for row,entry in approved:
            daemon=row.get('daemon') or {}
            key=dict(policy=row['policy'],backend=row['backend'],width=row['width'],steps=row['steps'],batch=row['batch'],jobs=row['jobs'],
                     requests=row['requests'],arrival_trace_sha256=row['arrival_trace_sha256'],managed_budget_bytes=row['managed_budget_bytes'],
                     active_limit=daemon.get('hybrid_max_active'),quantum_ms=daemon.get('quantum_ms'),
                     shmem=daemon.get('shmem'),hostmem_base=daemon.get('hostmem'),hostmem_burst_mib=daemon.get('hostmem_burst_mib'),
                     build_identity_sha256=row['build_identity_sha256'],
                     worker_sha256=row['worker_sha256'],llm_worker_sha256=row['llm_worker_sha256'],
                     runner_sha256=row.get('runner_sha256'),sampler_sha256=row.get('sampler_sha256'),
                     monitor_identity_sha256=row.get('monitor_identity_sha256'),
                     monitor_cohort=(row.get('monitor_identity') or {}).get('cohort','LEGACY_UNANNOTATED'),
                     data_manifest=row['data_manifest'],model_manifest=row['model_manifest'])
            cells[json.dumps(key,sort_keys=True)].append((row,entry))
        summaries=[]
        for key,values in cells.items():
            summaries.append(dict(configuration=json.loads(key),run_ids=[r['run_id'] for r,_ in values],
                distinct_seeds=sorted({r['seed'] for r,_ in values}),independent_seed_count=len({r['seed'] for r,_ in values}),
                application_makespan_s=metric_summary([e.get('application_makespan_s') for _,e in values]),
                foreground_p95_ttft_ms=metric_summary([(e.get('foreground') or {}).get('latency_ms',{}).get('ttft_ms',{}).get('p95') for _,e in values])))
        record=dict(name=group.get('name'),role=group['role'],requested_attempts=attempt_count,entries=entries,
                    attempted_summary_rows=attempt_count,control_only_rows=controls,
                    located_run_attempts=len(group.get('runs',[])),control_only_attempts=len(controls),
                    phase=group.get('phase'),monitor_cohort=group.get('monitor_cohort'),requested_widths=group.get('requested_widths'),
                    comparison_set=group.get('comparison_set'),requests=group.get('requests'),
                    planned_attempts=group.get('planned_attempts',len(group.get('runs',[]))),
                    unexecuted_plan_count=group.get('unexecuted_plan_count',0),
                    cohort_status=group.get('cohort_status','NOT_DECLARED_LEGACY_DESIGN'),
                    performance_summary_allowed=group.get('performance_summary_allowed',True) is True and not group_errors and group.get('role')!='probe',
                    input_integrity_status='FAIL' if group_errors else 'PASS',
                    cohort_sources=group.get('sources',[]),cohort_errors=group.get('errors',[]),
                    required_monitor_cohort=group.get('required_monitor_cohort'),
                    source_status_counts=dict(Counter(e['source_status'] for e in entries)+control_statuses),
                    run_source_status_counts=dict(Counter(e['source_status'] for e in entries)),
                    control_source_status_counts=dict(control_statuses),
                    eligible_completed_runs=sum(e['eligible'] for e in entries),configuration_cells=summaries,errors=group_errors,
                    warning='Performance summaries are conditional on completion; failures and safety refusals remain explicit and must accompany every comparison.')
        report['groups'].append(record);report['errors'].extend(group_errors)
    report['unassigned_run_ids']=[r['run_id'] for r in rows if r['run_id'] not in assigned]
    report['pressure_definition']='rho = sum independently measured Native solo incremental peaks / (baseline physical free GPU bytes - predeclared GPU safety floor). Peaks need not coincide; rho>1 does not prove physical-memory OOM or simultaneous GPU residency.'
    report['state_definition']='Recorded live model/gradient/Adam storage is logical state. It is not the sum of solo peaks, nor NVML sampled physical GPU consumption.'
    return report


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__);parser.add_argument('--root',required=True,type=Path)
    parser.add_argument('--design',type=Path);parser.add_argument('--output',required=True,type=Path)
    args=parser.parse_args(); report=assemble(inventory(args.root),read(args.design) if args.design else None)
    if args.design: report['design_receipt']=receipt(args.design)
    with args.output.open('x') as handle: json.dump(report,handle,indent=2)
    print(json.dumps(dict(attempts=report['total_attempts'],status_counts=report['all_attempt_status_counts'],errors=report['errors'])))
    raise SystemExit(1 if report['errors'] else 0)
