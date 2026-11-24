"""Offline independent final-six E5 raw replay and small admission receipt.

Run only after GPU work stops. All six original final-profile pilots must pass;
no substitution, ignored scene miss or budget reselection is accepted. A PASS
receipt does not launch anything: the separately frozen leaf gate, original
18-cell manifest, external case freeze and immutable claims remain required.
"""
import argparse
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import re
import sys
from datetime import datetime

HERE=Path(__file__).resolve().parent
MIB=1024**2
IDS={(1,p,s) for p in ('steady','burst') for s in ('wait','global','local')}
PROFILES={'steady':'2e7e606880717e9242853366d43d9e73ff8777a7c56540be0eea274b240bc3a8',
          'burst':'f6ad0afb28dcb66a3cc93869b383d760e0cd15e139b9bbf9d2b81cf258e93f03'}
AMENDMENT_SHA='e80b1ee32398a369985060ae041802966aec65e2fbb830fd805cf22ea648fa47'
PRIOR_PLAN_SHA='ea11b01c18142690288a1c3560a90f4a012e99db4f2f689b01c4251f770352e4'
PILOT_PLAN_SHA='3b389ae9e5569dcf97fd5cd4a909a79680c25deaf949880b73d1d8b3fd522276'
BATCH_ID='batch03'
DEPS={'e5_cohort_audit_v10.py':'cf40e49094f97ba9a19126dfe2a50de721f7e4db04f39dc2223799eae06dd676',
      'e5_startup_audit_v7.py':'f2e55f3d44044ba4bb974b36d7ab0a4d6a67d48c5d6e865d137cc5e02a6dcc2e',
      'e5_protocol_audit_v3.py':'548b69e4015a3d624eb5490a4bb31cdf5c92345c54537fe1b181c567dc5db1fa',
      'e5_restore_schedule_audit_v2.py':'6c8c3e649f5e3e250d6a13921afffd3c6bdcc4f7b155d6dbb5ea7d64caf25034',
      'e5_resident_pressure_audit_v2.py':'e2f558e0488fe455bc75bb7b4ca9fc727ff74d25a831c7ecfb4ea5973c93f904',
      'e5_calibration_analysis_v3b.py':'437912c43ded501d96b91334ca2269d77ad3fe9dc3418be52d36cb504eb4da60',
      'e5_budget_gate_v1.py':'c1d0bef10d560b1124754a17efc697c6577a1ab832f86f743fdf4d6fb030ea4b'}


def sha(path):
    value=hashlib.sha256()
    with Path(path).open('rb') as stream:
        for block in iter(lambda:stream.read(MIB),b''):value.update(block)
    return value.hexdigest()
def need(ok,message):
    if not ok:raise ValueError(message)
def js(path):return json.loads(Path(path).read_text(encoding='utf-8-sig'))
def runtime_path(path):
    value=Path(path).resolve().as_posix()
    return '/mnt/'+value[0].lower()+value[2:] if re.match(r'^[A-Za-z]:/',value) else value
def local_path(path):
    if os.name=='nt' and re.match(r'^/mnt/[a-z]/',str(path)):return Path(str(path)[5].upper()+':/'+str(path)[7:])
    return Path(path)
def module(name):
    path=HERE/name;need(sha(path)==DEPS[name],'Frozen independent implementation changed: '+name)
    spec=importlib.util.spec_from_file_location('preformal_raw_'+path.stem,path)
    value=importlib.util.module_from_spec(spec);sys.modules[spec.name]=value;spec.loader.exec_module(value);return value
def write_new(path,value):
    path=Path(path);path.parent.mkdir(parents=True,exist_ok=True)
    with path.open('x',encoding='utf-8') as stream:json.dump(value,stream,indent=2);stream.write('\n')
    return sha(path)


class RawInputs:
    def __init__(self):self.rows={}
    def bind(self,path,expected=None):
        path=Path(path).resolve();before=path.stat();actual=sha(path);after=path.stat()
        need((before.st_size,before.st_mtime_ns)==(after.st_size,after.st_mtime_ns),'Raw input changed during hash')
        if expected is not None:need(actual==expected,'Bound raw input changed: '+str(path))
        key=runtime_path(path)
        row=dict(path=key,mirror_path=str(path),sha256=actual,bytes=after.st_size)
        need(key not in self.rows or self.rows[key]==row,'Previously bound raw input changed during replay')
        self.rows[key]=row;return path
    def binding(self,value):
        target=local_path(value['path'])
        if not target.is_file() and value.get('mirror_path'):target=Path(value['mirror_path'])
        return self.bind(target,value['sha256'])
    def report_inputs(self,root,report):
        root=Path(root).resolve()
        for name,digest in report['inputs_sha256'].items():
            target=(root/name).resolve();need(target.is_relative_to(root),'Report raw input escaped case root')
            self.bind(target,digest)
    def report(self,root,binding,schema,checker):
        root=Path(root).resolve();path=(root/binding['file']).resolve()
        need(path.is_relative_to(root),'Report path escaped original case')
        self.bind(path,binding['sha256']);report=js(path)
        need(report['schema']==schema and report['checker_sha256']==checker and report['status']=='PASS'
             and not report['errors'] and not report['missing'],'Original independent report is not a complete frozen PASS')
        self.report_inputs(root,report);return report,path


def crosscheck_intervals(independent,accounting):
    """Compare all accepted/rejected intervals, not only the favorable maximum."""
    left=independent['details'];right=accounting['details']['full_resident_counterfactual_ABC']
    need(independent['status']=='PASS_RAW_RESIDENT_BOUND' and right['qualified'] is True,
         'Both independent resident reconstructions must qualify')
    need(left['common_window_ns']==right['base_interval_ns']
         and left['maximum_counterfactual_ABC_bytes']==right['counterfactual_keep_B_resident_ABC_lower_bytes'],
         'Independent common interval or peak lower bound disagrees')
    own={tuple(row['interval_ns']):row for row in left['candidate_intervals']}
    eligible={tuple(row['interval_ns']):row for row in right['eligible_intervals']}
    rejected={tuple(row['interval_ns']):row for row in right['rejected_intervals']}
    need(set(own)==set(eligible)|set(rejected) and not(set(eligible)&set(rejected)), 'Candidate interval denominator differs')
    for interval,row in own.items():
        need(row['eligible']==(interval in eligible),'Candidate qualification differs between independent algorithms')
        if not row['eligible']:continue
        other=eligible[interval]
        need(row['counterfactual_ABC_bytes']==other['counterfactual_keep_B_resident_ABC_lower_bytes']
             and row['B_exact_sealed_bytes']==other['B_exact_sealed_bytes'],'Complete interval byte bound differs')
        for role in ('A','C'):
            ours={(h['idx'],h['generation']):(h['bytes'],h['allocation_pointer'],h['base']) for h in row['selected_generations'][role]}
            theirs={(h['idx'],h['generation']):(h['bytes'],h['allocation_pointer']) for h in other['role_proofs'][role]['handles']}
            need({key:value[:2] for key,value in ours.items()}==theirs,'Independent whole selected generation set differs')
    need(set(map(tuple,left['maximum_tied_intervals']))=={tuple(r['interval_ns']) for r in right['eligible_intervals']
         if r['interval_id'] in right['maximum_tie_interval_ids']},'Maximum tie set differs')


def timestamp(value):return datetime.fromisoformat(value).timestamp()


def audit_host_wait_rows(rows,launch_sha,policy):
    """Replay the existing sampled waiting rule; timeout is not a case attempt."""
    need(len(rows)>=2,'Waiting observations or terminal record missing')
    samples,terminal=rows[:-1],rows[-1]
    need(terminal['status'] in ('UNEXECUTED_HOST_NOT_READY','HOST_READY_CALLING_ORIGINAL_RUNNER')
         and terminal['no_WSL_or_case_started_by_wait'] is True,'Unknown external wait terminal state')
    floor=policy['minimum_Windows_available_bytes'];required=policy['continuous_qualifying_seconds']
    need(floor==6979321856 and required==30 and policy['maximum_wait_seconds_per_invocation']==180,
         'Original sampled waiting policy differs')
    stable_since=None;previous=None;ready_count=0;stable=0
    for ordinal,row in enumerate(samples):
        now=timestamp(row['observed'])
        need(previous is None or now>previous,'External waiting samples are not ordered')
        need(row['minimum_bytes']==floor and row['required_stable_seconds']==required
             and row['launch_sha256']==launch_sha and row['case_started'] is False,'Wait sample belongs to different launch/rule')
        if row['available_bytes']>=floor:
            if stable_since is None:stable_since=now
        else:stable_since=None
        stable=now-stable_since if stable_since is not None else 0
        need(abs(row['stable_seconds']-stable)<0.0001,'Continuous qualifying window was not reset/recomputed correctly')
        ready=stable>=required
        need(row['ready'] is ready,'Waiting readiness disagrees with its sampled stable window')
        if ready:
            ready_count+=1
            need(ordinal==len(samples)-1,'Waiting continued after original ready dispatch')
        previous=now
    need(timestamp(terminal['time'])>=previous,'Wait terminal predates its samples')
    success=terminal['status']=='HOST_READY_CALLING_ORIGINAL_RUNNER'
    need((ready_count==1) if success else (ready_count==0),'Wait timeout cannot claim an application launch')
    return dict(classification=terminal['status'],samples=len(samples),observed_stable_seconds=stable,
                first_observed=timestamp(samples[0]['observed']),terminal_time=timestamp(terminal['time']))


def audit_host_admission(raw,item,policy):
    evidence=item['host_admission'];launch_path=raw.binding(evidence['launch']);launch=js(launch_path)
    outer_path=raw.binding(evidence['outer_launch']);basename=item['root'].rsplit('/',1)[1]
    need(launch['case_name']==basename and launch['phase']=='pilot' and launch['arrival']==item['arrival']
         and launch['strategy']==item['strategy'] and launch['repeat']==item['repeat'],'External launch differs from original cell')
    attempts=evidence['wait_attempts']
    expected={p.resolve() for p in launch_path.parent.glob(basename+'-host-wait-*.jsonl')}
    supplied={local_path(b['path']).resolve() for b in attempts}
    need(expected==supplied and len(attempts)==len(supplied)>0,'A waiting attempt was omitted, duplicated or substituted')
    proved=[]
    for binding in attempts:
        path=raw.binding(binding);rows=[json.loads(s) for s in path.read_text(encoding='utf-8-sig').splitlines() if s]
        proof=audit_host_wait_rows(rows,evidence['launch']['sha256'],policy)
        proved.append(dict(binding,**proof))
    proved.sort(key=lambda row:row['first_observed'])
    need(all(a['terminal_time']<=b['first_observed'] for a,b in zip(proved,proved[1:])), 'External waiting attempts overlap')
    need(all(x['classification']=='UNEXECUTED_HOST_NOT_READY' for x in proved[:-1])
         and proved[-1]['classification']=='HOST_READY_CALLING_ORIGINAL_RUNNER','Only final ready wait may dispatch the original case')
    outer=[json.loads(s) for s in outer_path.read_text(encoding='utf-8-sig').splitlines() if s]
    calls=[x for x in outer if x.get('launch_called') is True];exits=[x for x in outer if 'controller_exit_code' in x]
    need(len(calls)==len(exits)==1 and exits[0]['controller_exit_code']==0 and calls[0]['case']==basename
         and calls[0]['runner_sha256']==launch['bindings']['runner']['sha256'], 'Original runner/controller attempt count or completion differs')
    need(any(x.get('launch_sha256')==evidence['launch']['sha256'] for x in outer)
         and timestamp(calls[0]['time'])>=proved[-1]['terminal_time'],'Controller launch did not follow its qualified external waiting attempt')
    return dict(**{k:item[k] for k in ('case_id','execution_case_id','batch_id','root')},
        launch=evidence['launch'],outer_launch=evidence['outer_launch'],wait_attempts=proved,
        winning_wait_sha256=proved[-1]['sha256'],controller_calls=1,controller_exit_code=0)


def audit(spec_path,output_dir):
    spec_path=Path(spec_path).resolve();output_dir=Path(output_dir).resolve()
    need(not output_dir.exists(),'Prior raw aggregate attempt is preserved; use a new output directory')
    output_dir.mkdir(parents=True)
    raw=RawInputs();errors=[];missing=[];pilots=[];preloads={};host_bindings=[];prior_batches=[];host_policy=None;budget_summary=None;common=None;profiles={}
    try:
        raw.bind(spec_path);spec=js(spec_path)
        for filename,digest in DEPS.items():raw.bind(HERE/filename,digest)
        need(spec['schema']=='e5-preformal-raw-input-v5' and spec['status']=='FROZEN_ORIGINAL_PILOT_EVIDENCE_BINDINGS'
             and spec['formal_launch_authorized'] is False,'Explicit prospective raw-input binding is required')
        need(spec['pilot_plan']['sha256']==PILOT_PLAN_SHA,'The original fixed six-pilot plan was replaced')
        plan=js(raw.binding(spec['pilot_plan']))
        need(plan['schema']=='e5-final6-pilot-plan-v1' and plan['status']=='FROZEN_PILOT_EXECUTION_PLAN'
             and plan['planned_cases']==6 and plan['formal_launch_authorized'] is False,
             'Original pilot execution plan identity differs')
        need(spec['audit_amendment']['sha256']==AMENDMENT_SHA,'Unreviewed offline audit correction')
        amendment=js(raw.binding(spec['audit_amendment']))
        need(amendment['schema']=='e5-final6-audit-amendment-v1' and amendment['original_plan']['sha256']==PRIOR_PLAN_SHA
             and amendment['resume_original_remaining_cells'] is True, 'Audit correction must preserve original pilot plan')
        need(amendment['runtime_identity']==plan['runtime_identity'], 'Offline audit correction changed frozen runtime identity')
        for filename,digest in amendment['whole_checker_dependency_sha256'].items():raw.bind(HERE/filename,digest)
        need(len(spec['pilots'])==6 and {(r['repeat'],r['arrival'],r['strategy']) for r in spec['pilots']}==IDS,
             'All six original pilot identities required')
        fields=('case_id','execution_case_id','batch_id','repeat','arrival','strategy','root')
        need([{k:r[k] for k in fields} for r in spec['pilots']]==[{k:r[k] for k in fields} for r in plan['cases']],
             'Original six-pilot order or root identity changed')
        need(spec['prior_batches_preserved']==plan['prior_batches_preserved'], 'Earlier stopped batch outcomes were removed or relabelled')
        prior_batches=plan['prior_batches_preserved']
        for previous in prior_batches:raw.binding(previous['outcome'])
        host_policy=plan['external_host_admission_policy'];raw.binding(host_policy['implementation_binding'])
        need(spec['external_host_admission_policy']==host_policy, 'External waiting policy changed')
        runtime=plan['runtime_identity']
        planned_identity=dict(controller_sha256=runtime['script_sha256']['controller'],worker_sha256=runtime['script_sha256']['worker'],
            script_sha256=runtime['script_sha256'],build_manifest_sha256=runtime['build_manifest_sha256'],
            source_manifest_sha256=runtime['source_manifest_sha256'],binary_sha256=runtime['binary_sha256'])
        need(spec['identity']==planned_identity,'Raw adapter final implementation differs from original pilot plan')
        need(set(spec['profiles'])=={'steady','burst'},'Both fixed profiles required')
        for arrival,binding in spec['profiles'].items():
            need(binding['sha256']==PROFILES[arrival],'Candidate profile was revised after selection')
            profiles[arrival]=js(raw.binding(binding))
        shared=('training','managed_mib','quota_mib','shmem_mib','c_arrival_offset_ns','driver_version','restore_policy','scene_policy','budget_selection')
        need(all(profiles['steady'][k]==profiles['burst'][k] for k in shared),'Common work, budget or timing rule differs by arrival')
        selection_path=raw.binding(spec['selection']);selection=js(selection_path)
        need(all(p['budget_selection']==selection for p in profiles.values()),'Profile omitted or changed original selection receipt')
        budget=module('e5_budget_gate_v1.py');calibrations=[]
        for item in selection['independent_calibration_reports']:
            root=local_path(item['root']);report_path=raw.bind(root/item['report'],item['sha256']);report=js(report_path)
            need(report['status']=='PASS_RAW_RESIDENT_BOUND' and report['checker_sha256']==DEPS['e5_resident_pressure_audit_v2.py']
                 and not report['errors'] and not report['missing'],'Original calibrated resident proof changed or failed')
            raw.report_inputs(root,report);design=js(raw.bind(root/'design.json'))
            calibrations.append(dict(strategy=design['strategy'],**{key:report['details'][key] for key in (
                'role_reservation_upper_bytes','pair_conservative_upper_bytes','maximum_counterfactual_ABC_bytes')}))
        budget.validate_calibration_selection(selection,calibrations)
        # Rehash all twelve approved Native truth sets, including seeds not used
        # by the repeat1 pilots. Reference reuse remains explicitly role-scoped.
        seen_references=set()
        for profile in profiles.values():
            for refs in profile['native_references'].values():
                for role,reference in refs.items():
                    root=local_path(reference['root']);key=(str(root),reference['audit_file'])
                    if key in seen_references:continue
                    seen_references.add(key);approval=js(raw.bind(root/reference['audit_file'],reference['audit_sha256']))
                    need(approval['status']=='PASS' and approval['reference_eligible'] is True and approval['role']==role
                         and not approval['errors'] and not approval['missing'],'Native reference is not independently eligible')
                    raw.report_inputs(root,approval)
        need(len(seen_references)==12,'Exact six arrival-specific A plus six new-width B/C Native references required')
        whole=module('e5_cohort_audit_v10.py');startup=module('e5_startup_audit_v7.py')
        for filename,digest in whole.DEPENDENCIES.items():raw.bind(HERE/filename,digest)
        resident=module('e5_resident_pressure_audit_v2.py');analyzer=module('e5_calibration_analysis_v3b.py')
        positive=raw.binding(spec['positive_control']);build=local_path(spec['build_snapshot_root']).resolve()
        build_manifest=js(raw.bind(build/'build-manifest.json',spec['identity']['build_manifest_sha256']))
        source_manifest=js(raw.bind(build/'source-manifest.json',spec['identity']['source_manifest_sha256']))
        for name,record in source_manifest['files'].items():raw.bind(build/'source'/name,record['sha256'])
        for name,digest in build_manifest['binary_sha256'].items():raw.bind(build/'binaries'/name,digest)
        for arrival,entry in spec['preloads'].items():
            preload_root=local_path(entry['mirror_root']).resolve()
            gate_path=raw.bind(preload_root/'cpu-preload-gate.json',entry['gate_sha256']);gate=js(gate_path)
            need(gate['status']=='PASS' and gate['profile_sha256']==PROFILES[arrival]
                 and gate['controller_sha256']==spec['identity']['controller_sha256'], 'Original CPU gate changed')
            fresh_preload=whole.audit_case(preload_root,expected_freeze_sha256=entry['input_freeze_sha256'],
                positive_control_path=positive,positive_control_sha256=spec['positive_control']['sha256'],build_snapshot_root=build)
            need(fresh_preload['status']=='PASS' and fresh_preload['phase']=='cpu_preload', 'Fresh independent CPU preload replay failed')
            raw.report_inputs(preload_root,fresh_preload)
            fresh_path=output_dir/('preload-'+arrival+'-independent.json');fresh_sha=write_new(fresh_path,fresh_preload)
            preloads[arrival]=dict(cpu_preload=dict(path=runtime_path(gate_path),sha256=sha(gate_path),status='PASS',checker_sha256=gate['controller_sha256']),
                cpu_preload_independent_audit=dict(path=runtime_path(fresh_path),sha256=fresh_sha,status='PASS',checker_sha256=DEPS['e5_cohort_audit_v10.py']))
        need(set(preloads)=={'steady','burst'},'Both original CPU preload replays required')
        rows=[]
        for item in spec['pilots']:
            repeat,arrival,strategy=(item[k] for k in ('repeat','arrival','strategy'))
            expected_id=f'e5-pilot-r1-{arrival}-{strategy}'
            expected_root=f'/home/biubiu/nixie-experiments/e5-cohort-pilot-r1-{arrival}-{strategy}-03'
            need(item['batch_id']==BATCH_ID and item['execution_case_id']==f'e5-pilot-batch03-r1-{arrival}-{strategy}', 'Batch03 execution identity differs')
            need(item['case_id']==expected_id and item['root']==expected_root,'Original pilot root/id replaced')
            root=local_path(item['mirror_root']).resolve();need(root.name==expected_root.rsplit('/',1)[1],'Explicit mirror belongs to another original pilot')
            host_bindings.append(audit_host_admission(raw,item,host_policy))
            design=js(raw.bind(root/'design.json'));raw.bind(root/'input-freeze.json',item['input_freeze_sha256'])
            need(design['phase']=='pilot' and (design['repeat'],design['A']['arrival'],design['strategy'])==(repeat,arrival,strategy)
                 and design['input_freeze_sha256']==item['input_freeze_sha256']
                 and design['profile_sha256']==PROFILES[arrival],'Executed pilot differs from prospective cell/profile')
            raw.bind(root/'profile.json',PROFILES[arrival])
            current=dict(controller_sha256=design['script_sha256']['controller'],worker_sha256=design['script_sha256']['worker'],
                script_sha256=design['script_sha256'],build_manifest_sha256=design['build_manifest_sha256'],
                source_manifest_sha256=design['source_manifest_sha256'],binary_sha256=design['binary_sha256'])
            if common is None:common=current
            need(current==common==spec['identity'],'Six pilots do not use one explicitly frozen final implementation')
            original,whole_path=raw.report(root,item['whole_report'],'e5-whole-case-independent-audit-v10',DEPS['e5_cohort_audit_v10.py'])
            raw.report(root,item['startup_report'],'e5-startup-order-independent-audit-v7',DEPS['e5_startup_audit_v7.py'])
            protocol,protocol_path=raw.report(root,item['protocol_report'],'e5-three-role-protocol-audit-v3',DEPS['e5_protocol_audit_v3.py'])
            restore,restore_path=raw.report(root,item['restore_report'],'e5-restore-schedule-independent-audit-v2',DEPS['e5_restore_schedule_audit_v2.py'])
            fresh=whole.audit_case(root,expected_freeze_sha256=item['input_freeze_sha256'],
                positive_control_path=positive,positive_control_sha256=spec['positive_control']['sha256'],
                preload_root=local_path(item['preload_mirror_root']),build_snapshot_root=build)
            need(fresh['status']=='PASS' and fresh['safety_and_numerics_passed'] is True and not fresh['scene_missing']
                 and fresh['observations']['scenario']['status']=='COVERED','Fresh whole hard/scene replay failed; no pilot may be dropped')
            raw.report_inputs(root,fresh)
            for role in ('A','B','C'):raw.report_inputs(root,fresh['gates']['numerical_'+role])
            raw.report_inputs(root,fresh['gates']['protocol']);raw.report_inputs(root,fresh['gates']['restore_schedule'])
            raw.report_inputs(local_path(item['preload_mirror_root']),fresh['gates']['preload'])
            fresh_start=startup.audit_case(root,item['input_freeze_sha256'])
            need(fresh_start['status']=='PASS','Fresh startup sequence replay failed');raw.report_inputs(root,fresh_start)
            analysis=analyzer.analyze_case(root,24*MIB,protocol_path,item['protocol_report']['sha256'])
            need(analysis['status']=='PASS_ACCOUNTING_ANALYSIS' and not analysis['errors'] and not analysis['missing'],
                 'Complete raw managed accounting does not qualify')
            need(analysis['method_contract_sha256']==selection['method_contract_sha256'],'Resident method contract differs from prospective selection')
            raw.bind(HERE/analysis['method_contract_file'],selection['method_contract_sha256'])
            raw.report_inputs(root,analysis)
            details=analysis['details'];peaks={role:value['reservation_upper_bytes'] for role,value in details['role_lifecycle_peaks'].items()}
            row=dict(repeat=repeat,arrival=arrival,strategy=strategy,hard_status='PASS',scene_status='PASS',
                complete_work=dict(A_requests=48,A_tokens_per_request=16,B_total_steps=64,C_total_steps=64),
                managed_budget_bytes=design['managed_mib']*MIB,quota_bytes={k:v*MIB for k,v in design['quota_mib'].items()},
                shmem_bytes=design['shmem_mib']*MIB,role_reservation_upper_bytes=peaks,
                pair_conservative_upper_bytes=details['pair_capacity_conservative_upper_bounds']['bytes'])
            independent=None
            if strategy!='wait':
                independent=resident.audit_case(root,protocol_path,item['protocol_report']['sha256'])
                crosscheck_intervals(independent,analysis);raw.report_inputs(root,independent)
                need(independent['details']['role_reservation_upper_bytes']==peaks
                     and independent['details']['pair_conservative_upper_bytes']==row['pair_conservative_upper_bytes'],
                     'Independent full-lifecycle upper bounds disagree')
                row.update(maximum_counterfactual_ABC_bytes=independent['details']['maximum_counterfactual_ABC_bytes'],
                    B_exact_sealed_bytes=details['B_complete_sealed_payload']['payload_bytes'],
                    qualified_intervals=independent['details']['qualified_intervals'],
                    positive_whole_B_both_directions=all(details['B_direction_extent_accounting'][x]['all_complete'] for x in ('evict','restore')))
            else:row['maximum_counterfactual_ABC_bytes']=None
            rows.append(row)
            case_out=output_dir/expected_id
            analysis_path=case_out/'accounting.json';write_new(analysis_path,analysis)
            if independent is not None:write_new(case_out/'independent-resident.json',independent)
            budget_report=dict(schema='e5-pilot-bound-budget-audit-v1',status='PASS',errors=[],missing=[],checker_sha256=sha(__file__),
                case_id=expected_id,root=item['root'],bound_row=row,
                accounting_report_sha256=sha(analysis_path),independent_resident_report_sha256=sha(case_out/'independent-resident.json') if independent else None)
            budget_path=case_out/'budget.json';budget_sha=write_new(budget_path,budget_report)
            pilots.append(dict(case_id=expected_id,execution_case_id=item['execution_case_id'],batch_id=BATCH_ID,root=item['root'],mirror_root=str(root),repeat=repeat,arrival=arrival,strategy=strategy,
                profile_sha256=PROFILES[arrival],input_freeze_sha256=item['input_freeze_sha256'],whole_report_sha256=sha(whole_path),
                protocol_report_sha256=item['protocol_report']['sha256'],startup_report_sha256=item['startup_report']['sha256'],
                restore_report_sha256=sha(restore_path),budget_report_sha256=budget_sha,budget_report_path=runtime_path(budget_path)))
        budget_summary=budget.evaluate_six_pilots(rows,selection)
    except (OSError,ValueError,KeyError,TypeError,IndexError,StopIteration) as exc:errors.append(repr(exc))
    raw_list=dict(schema='e5-preformal-raw-input-manifest-v1',status='COMPLETE' if not errors and len(pilots)==6 else 'PARTIAL_FAILED_REPLAY',
        inputs=[raw.rows[key] for key in sorted(raw.rows)],count=len(raw.rows),rehash_required_at_full_batch_end=True)
    raw_list_path=output_dir/'raw-inputs-manifest.json';raw_list_sha=write_new(raw_list_path,raw_list)
    receipt=dict(schema='e5-preformal-raw-validation-v1',status='FAIL' if errors or len(pilots)!=6 else 'PASS',
        formal_budget_eligible=not errors and len(pilots)==6,formal_launch_authorized=False,expected_pilots=6,verified_pilots=len(pilots),
        errors=errors,missing=missing,identity=common,profile_sha256=PROFILES,pilot_bindings=pilots,preload_bindings=preloads,
        prior_batches_preserved=prior_batches,external_host_admission_policy=host_policy,host_admission_bindings=host_bindings,
        selection_sha256=sha(selection_path) if 'selection_path' in locals() else None,budget_summary=budget_summary,
        raw_inputs_manifest=dict(path=runtime_path(raw_list_path),sha256=raw_list_sha,count=len(raw.rows)),
        checker_sha256=sha(__file__),dependency_sha256=DEPS,
        spec_sha256=sha(spec_path),pilot_plan=spec.get('pilot_plan') if 'spec' in locals() else None,original_pilot_plan_sha256=PILOT_PLAN_SHA,batch_id=BATCH_ID,prior_stopped_plan_sha256=PRIOR_PLAN_SHA,audit_amendment=spec.get('audit_amendment') if 'spec' in locals() else None,
        limits=['No cell replacement or discarded hard/scene failure. Failed raw replay is retained.',
                'Leaf/manifest/case-freeze/claims are separate authorization stages, in that acyclic order.',
                'Full managed retained-set counterfactual is not irreducible demand or physical GPU OOM.',
                'Final batch must rehash this raw manifest and all actual formal evidence.'])
    write_new(output_dir/'raw-validation-receipt.json',receipt)
    return receipt


if __name__=='__main__':
    parser=argparse.ArgumentParser();parser.add_argument('spec');parser.add_argument('--output-dir',required=True)
    args=parser.parse_args();result=audit(args.spec,args.output_dir)
    print(json.dumps({key:result[key] for key in ('status','formal_budget_eligible','verified_pilots','errors','missing')}))
    raise SystemExit(0 if result['status']=='PASS' else 1)
