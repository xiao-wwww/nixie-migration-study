"""CPU-only cohort membership from source summaries, never from successful-run search.

All inputs are read-only. A failed/incomplete phase suppresses its entire
performance summary while retaining every partial row and its planned denominator.
Final invocation writes a new file with mode x; no old design/report is replaced.
"""
import argparse
from collections import Counter
import hashlib
import json
from pathlib import Path

FAMILIES={'capacity-runs','mixed-capacity-runs','cache-capacity-runs'}
LEGACY_RESUME='20261024-042104-260125-screening-resume-summary.json'
SUPPORTED_V2_PHASES={'native':12,'nixie':12,'mixed-native':12,'mixed-nixie':12}
EXPECTED_COMPARISONS={
    'CAPACITY_V2_SUPPORTED':{'native':12,'nixie':12},
    'MIXED_REQUEST24_V1':{'mixed-native':12,'mixed-nixie':12},
    'MIXED_WINDOW48_V1':{'mixed-native':12,'mixed-nixie':12}}


def read(path):return json.loads(Path(path).read_text(encoding='utf-8-sig'))
def sha(path):return hashlib.sha256(Path(path).read_bytes()).hexdigest()
def receipt(path,root):
    path=Path(path)
    return dict(path=str(path.relative_to(root)),bytes=path.stat().st_size,sha256=sha(path))


def run_folder(root,row):
    parts=Path(row.get('path','')).parts
    if len(parts)>=2 and parts[-2] in FAMILIES:
        return root/parts[-2]/parts[-1]
    if row.get('run_id'):
        matches=[root/family/row['run_id'] for family in FAMILIES if (root/family/row['run_id']).is_dir()]
        if len(matches)==1:return matches[0]
    raise ValueError('Missing or ambiguous run path: '+str(row))


def selected_report(row,default):
    filename=row.get('validation_filename') or row.get('validation') or default
    if not isinstance(filename,str) or Path(filename).name!=filename:
        raise ValueError('Selected report must be an explicit filename within the run')
    return filename


def group(root,name,role,rows,planned,default_report,source_paths=(),completion=None,
          required_monitor=None,allow_performance=True,active_window_required=False):
    errors=[];runs=[];seen=set();control=[]
    for index,row in enumerate(rows):
        # A three-job wrapper can reject before a case directory exists.
        if not row.get('path') and not row.get('run_id'):
            control.append(dict(summary_row=index,record=row))
            if row.get('status')!='NOT_RUN_SAFETY':errors.append('Unlocated non-refusal row '+str(index))
            continue
        try:
            folder=run_folder(root,row);run_id=folder.name
            if run_id in seen:errors.append('Duplicate run in cohort: '+run_id)
            seen.add(run_id)
            default=default_report(row) if callable(default_report) else default_report
            filename=selected_report(row,default)
            item=dict(run_id=run_id,run_family=folder.parent.name,validation=filename,
                      summary_row=index,summary_record=row)
            for key in ('original_validation_status','correction_filename','validation_sha256'):
                if key in row:item[key]=row[key]
            source=read(folder/'results.json');validation=read(folder/filename);metadata=read(folder/'metadata.json')
            item.update(source_status=source.get('status'),validation_status=validation.get('status'),
                        source_receipt=receipt(folder/'results.json',root),
                        selected_validation_receipt=receipt(folder/filename,root))
            expected=row.get('status',row.get('source_status'))
            if expected!=source.get('status'):errors.append(run_id+': summary/source status mismatch')
            for key in ('width','seed','steps','batch','backend','policy'):
                if key not in row:continue
                if key=='policy' and row[key]=='solo' and metadata.get(key)=='native-solo-screening':continue
                if row[key]!=metadata.get(key):errors.append(run_id+': summary/metadata '+key+' mismatch')
            if row.get('validation_status') is not None and row['validation_status']!=validation.get('status'):
                errors.append(run_id+': selected report status differs from summary')
            if row.get('validation_sha256') and row['validation_sha256']!=sha(folder/filename):
                errors.append(run_id+': selected report hash differs from summary')
            if row.get('backend_order_gate_pass') is False:errors.append(run_id+': backend gate failed')
            if row.get('backend_order_gate_pass') is True:
                actual_gate=read(folder/'backend-order-gate.json')
                if actual_gate.get('gate_pass') is not True:errors.append(run_id+': actual backend gate does not pass')
            if (active_window_required and row.get('policy') in {'temporal','hybrid'}) or 'active_window_status' in row or 'active_window_sha256' in row:
                window_path=folder/'active-request-state-window.json';window=read(window_path)
                item.update(active_window_status=window.get('status'),active_window_receipt=receipt(window_path,root))
                if row.get('active_window_status')!=window.get('status'):
                    errors.append(run_id+': active-window status differs from summary')
                if row.get('active_window_sha256')!=sha(window_path):
                    errors.append(run_id+': active-window hash missing or differs from summary')
            if required_monitor:
                monitor=read(folder/'monitor-identity.json')
                if monitor.get('cohort')!=required_monitor:errors.append(run_id+': wrong required monitor cohort')
                if row.get('monitor_identity') is not None and row['monitor_identity']!=monitor:
                    errors.append(run_id+': summary and per-run monitor identity differ')
            runs.append(item)
        except Exception as exc:
            errors.append('Row '+str(index)+': '+repr(exc))
            # Preserve the input row even when a file is absent/unreadable.
            if row.get('path') or row.get('run_id'):
                identifier=row.get('run_id') or Path(row['path']).name
                if not any(r['summary_row']==index for r in runs):
                    runs.append(dict(run_id=identifier,validation=row.get('validation_filename') or
                        (default_report(row) if callable(default_report) else default_report),
                        summary_row=index,summary_record=row,source_status='UNREADABLE_SOURCE_OR_REPORT'))
    valid_statuses={'PASS','NOT_RUN_SAFETY'}
    row_ok=all(r.get('source_status') in valid_statuses and r.get('validation_status')==r.get('source_status')
               and r.get('active_window_status','PASS')=='PASS' for r in runs)
    declared=(completion or {}).get('status')
    if declared is not None:
        status=declared
        if completion.get('attempted')!=len(rows):errors.append('completion attempted count differs from summary')
        if completion.get('planned')!=planned:errors.append('completion planned count differs from design')
    else:
        status='PASS' if len(rows)==planned and row_ok else ('FAIL' if any(r.get('source_status')=='FAIL' for r in runs) else 'INCOMPLETE')
    if status=='PASS' and (len(rows)!=planned or not row_ok or control):errors.append('PASS completion lacks all valid planned run rows')
    if errors:status='INVALID_COHORT_EVIDENCE' if status=='PASS' else status
    return dict(name=name,role=role,cohort_status=status,planned_attempts=planned,
        attempted_summary_rows=len(rows),unexecuted_plan_count=max(0,planned-len(rows)),
        performance_summary_allowed=bool(allow_performance and status=='PASS' and not errors),
        requires_active_window_for_nixie=active_window_required,
        required_monitor_cohort=required_monitor,sources=[receipt(p,root) for p in source_paths if p.is_file()],
        source_status_counts=dict(Counter(r.get('source_status') for r in runs)),
        runs=runs,control_only_rows=control,errors=errors,
        denominator_boundary='All summary rows retained; unexecuted planned points are distinct from failures, refusals and completed trials.')


def phase_group(root,directory):
    design_path=directory/'design.json';design=read(design_path)
    summary_path=directory/'summary.json';rows=read(summary_path) if summary_path.is_file() else []
    if not isinstance(rows,list):raise ValueError('Phase summary must be a list')
    completion_path=directory/'completion.json'
    completion=read(completion_path) if completion_path.is_file() else dict(status='INCOMPLETE',attempted=len(rows),planned=len(design['order']))
    phase=design['phase'];monitor=design['cohort']
    is_pilot=phase.endswith('pilot');is_mixed=phase.startswith('mixed')
    role='probe' if is_pilot or phase.endswith('diagnostic') else ('mixed' if is_mixed else 'native' if phase=='native' else 'formal')
    filename='independent-mixed-validation.json' if is_mixed else 'independent-capacity-validation.json'
    comparison=design.get('comparison_set',('MIXED_REQUEST24_V1' if is_mixed else 'HIGH_MONITOR_PILOT' if is_pilot else 'CAPACITY_V2_SUPPORTED'))
    result=group(root,'monitor-'+directory.name,role,rows,len(design['order']),filename,
        [design_path,summary_path,completion_path],completion,monitor,
        allow_performance=role!='probe' and design.get('allow_performance',True) is True,
        active_window_required=comparison=='MIXED_WINDOW48_V1')
    result.update(monitor_cohort=monitor,phase=phase,phase_directory=str(directory.relative_to(root)),
                  comparison_set=comparison,requests=design.get('requests',48 if comparison=='MIXED_WINDOW48_V1' else 24 if is_mixed else None),
                  requested_widths=design.get('requested_widths'),planned_order=design['order'],
                  driver_sha256=design.get('runner_sha256'),declared_completion=completion,
                  all_prospective_phase_orders=design.get('all_prospective_phase_orders'),
                  original_full_width_design=[8192,10240,12288])
    for index,row in enumerate(rows):
        if index>=len(design['order']):
            result['errors'].append('Summary longer than planned order');continue
        expected=design['order'][index]
        if any(row.get(key)!=value for key,value in expected.items()):
            result['errors'].append('Summary row '+str(index)+' differs from predeclared order')
        if row.get('monitor_identity')!=design.get('monitor_identity'):
            result['errors'].append('Summary row '+str(index)+' differs from phase monitor identity')
    if result['errors']:result['performance_summary_allowed']=False
    return result


def assemble(root):
    root=Path(root);groups=[];sources=[];missing=[];errors=[]
    def load_required(name):
        path=root/name
        if not path.is_file():missing.append(name);return None
        sources.append(receipt(path,root));return read(path)
    native=load_required('capacity-native-screening-summary.json')
    native_design=load_required('capacity-native-screening-design.json')
    if native is not None:
        groups.append(group(root,'legacy-native36','native',native,36,
            lambda row:'screening-capacity-validation.json' if row.get('policy')=='solo' else 'independent-capacity-validation.json',
            [root/'capacity-native-screening-summary.json',root/'capacity-native-screening-design.json']))
    tuning=load_required('capacity-quantum-tuning-completed-summary.json')
    tuning_design=load_required('capacity-quantum-tuning-design.json')
    if tuning is not None:
        groups.append(group(root,'legacy-tuning8','tuning',tuning,8,'independent-capacity-validation.json',
            [root/'capacity-quantum-tuning-completed-summary.json',root/'capacity-quantum-tuning-design.json']))
    initial=load_required('capacity-nixie-screening-summary.json')
    resumed=load_required(LEGACY_RESUME)
    formal_design=load_required('capacity-nixie-screening-design.json')
    if initial is not None and resumed is not None:
        # Resumed summary includes the original prefix, not six additional trials.
        keys=('path','status','validation_status','width','seed','max_active','policy')
        if len(resumed)<len(initial) or any(any(old.get(k)!=new.get(k) for k in keys) for old,new in zip(initial,resumed)):
            errors.append('Original formal summary is not an identical status/workload prefix of resume')
        groups.append(group(root,'legacy-formal18-partial','formal',resumed,18,'independent-capacity-validation.json',
            [root/'capacity-nixie-screening-summary.json',root/LEGACY_RESUME,root/'capacity-nixie-screening-design.json'],
            completion=dict(status='FAIL',attempted=len(resumed),planned=18),allow_performance=False))
    mixed=load_required('mixed-native-screening-summary.json')
    if mixed is not None:
        groups.append(group(root,'legacy-native-mixed12','mixed',mixed,12,'independent-mixed-validation.json',
            [root/'mixed-native-screening-summary.json',root/'mixed-native-screening-design.json']))
    cache_files=sorted(root.glob('*-native-cache-aware-series-summary.json'))
    if not cache_files:missing.append('*-native-cache-aware-series-summary.json')
    for path in cache_files:
        data=read(path);sources.append(receipt(path,root))
        groups.append(group(root,'cache-control-'+path.stem,'control',data['rows'],data['planned'],
            'independent-cache-capacity-validation.json',[path],data))
    phase_root=root/'direct-monitor-cohorts'
    if phase_root.is_dir():
        for directory in sorted(p for p in phase_root.iterdir() if p.is_dir()):
            try:groups.append(phase_group(root,directory))
            except Exception as exc:
                errors.append(str(directory.relative_to(root))+': '+repr(exc))
                groups.append(dict(name='monitor-'+directory.name,role='probe',cohort_status='INVALID_COHORT_EVIDENCE',
                    performance_summary_allowed=False,planned_attempts=None,runs=[],errors=[repr(exc)],
                    sources=[receipt(p,root) for p in directory.glob('*.json') if p.name in ('design.json','summary.json','completion.json')]))
    for comparison,phases in EXPECTED_COMPARISONS.items():
        pilots=[g for g in groups if g.get('comparison_set')==comparison and g.get('phase')=='mixed-window-pilot']
        if len(pilots)>1:errors.append('Multiple window pilots require an explicit prospective selection')
        pilot=pilots[0] if len(pilots)==1 else None
        for phase,planned in phases.items():
            if any(g.get('monitor_cohort')=='PERSISTENT_NVML_V2' and g.get('phase')==phase and g.get('comparison_set')==comparison for g in groups):continue
            prospective=(pilot or {}).get('all_prospective_phase_orders') or {}
            order=prospective.get(phase)
            if pilot and (not isinstance(order,list) or len(order)!=planned):
                errors.append('Window pilot prospective '+phase+' order is absent or differs from expected count')
            blocked=bool(pilot and pilot.get('cohort_status')!='PASS')
            groups.append(dict(name='persistent-v2-'+comparison+'-'+phase+'-not-started',role='mixed' if phase.startswith('mixed') else 'native' if phase=='native' else 'formal',
                phase=phase,monitor_cohort='PERSISTENT_NVML_V2',comparison_set=comparison,
                requests=48 if comparison=='MIXED_WINDOW48_V1' else 24 if phase.startswith('mixed') else None,
                cohort_status='BLOCKED_WINDOW_PRECONDITION' if blocked else 'NOT_STARTED',performance_summary_allowed=False,planned_attempts=planned,attempted_summary_rows=0,
                unexecuted_plan_count=planned,runs=[],errors=[],sources=(pilot or {}).get('sources',[]),planned_order=order,
                blocking_pilot=(pilot or {}).get('name'),
                boundary='Failed fixed-horizon pilot blocks all predeclared formal points without retries or horizon changes.' if blocked else 'Predeclared comparison work remains unexecuted; no phase directory or successful result is invented.',
                requested_widths=[8192,10240] if not phase.startswith('mixed') else [10240]))
    three_root=root/'three-job-capacity-series'
    three_dirs=sorted(p for p in three_root.iterdir() if p.is_dir()) if three_root.is_dir() else []
    for directory in three_dirs:
        path=directory/'summary.json'
        if not path.is_file():
            groups.append(dict(name='three-job-'+directory.name,role='feasibility',cohort_status='INCOMPLETE',
                performance_summary_allowed=False,planned_attempts=3,unexecuted_plan_count=3,runs=[],
                errors=['Series directory has no completion summary']));continue
        data=read(path)
        groups.append(group(root,'three-job-'+directory.name,'feasibility',data['rows'],3,
            'independent-capacity-validation.json',[path,directory/'monitor-addendum.json'],data,allow_performance=False))
    if not three_dirs:
        groups.append(dict(name='three-job-not-executed',role='feasibility',cohort_status='BLOCKED_MONITOR_PRECONDITION',
            performance_summary_allowed=False,planned_attempts=3,attempted_summary_rows=0,unexecuted_plan_count=3,
            runs=[],errors=[],sources=[receipt(root/'capacity-three-job-pilot-design.json',root)] if (root/'capacity-three-job-pilot-design.json').is_file() else [],
            boundary='Root stopped high W12288/three-job escalation after final V2 high-point monitor gate failure; CPU readiness is not GPU execution.'))
    identities={}
    for item in groups:
        for run in item.get('runs',[]):
            if run['run_id'] in identities:errors.append('Run appears in multiple cohorts: '+run['run_id'])
            identities[run['run_id']]=item['name']
    supplemental_design=root/LEGACY_RESUME.replace('-summary.json','-design.json')
    supplemental=read(supplemental_design) if supplemental_design.is_file() else {}
    if supplemental_design.is_file():sources.append(receipt(supplemental_design,root))
    return dict(schema='capacity-final-explicit-design-v2',groups=groups,sources=sources,missing_required_sources=missing,errors=errors,
        status='DRAFT_INPUTS_MISSING' if missing else 'ASSEMBLED_WITH_RETAINED_COHORT_FAILURES',
        grouping_policy='Membership comes from every source summary including failures/refusals. No newest-PASS discovery. Phase completion FAIL/unknown suppresses all phase performance summaries.',
        version_boundary='Monitor identity, build, runner, sampler and worker hashes remain separate performance configuration keys; legacy solo results remain mathematical references only for new monitor cohorts.',
        reduced_scope_v2_phase_plan=SUPPORTED_V2_PHASES,
        explicit_comparison_sets=EXPECTED_COMPARISONS,
        old_supplemental_recheck=dict(planned=supplemental.get('supplemental_budget',0),
            attempted=sum(row.get('attempt_role')=='supplemental_recheck' for row in (resumed or [])),
            boundary='Predeclared extra infrastructure check was not executed after the second original-phase safety abort; it is not an additional failed or completed trial.'),
        scope_boundary='Original full-range formal18 remains partial. Later two-width cohorts have their own 12-point designs and cannot complete or overwrite those 18 points. Probes, cache controls and three-job feasibility are separate.')


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--root',type=Path,required=True);parser.add_argument('--output',type=Path,required=True)
    args=parser.parse_args();value=assemble(args.root)
    with args.output.open('x',encoding='utf-8') as stream:json.dump(value,stream,indent=2)
    print(json.dumps(dict(groups=len(value['groups']),missing=value['missing_required_sources'],errors=value['errors'])))
    raise SystemExit(1 if value['errors'] or value['missing_required_sources'] else 0)
