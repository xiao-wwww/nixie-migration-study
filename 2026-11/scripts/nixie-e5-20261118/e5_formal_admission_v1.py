"""E5 bounded metadata admission and one-attempt ledger, with no GPU access.

Final pilot raw evidence is independently replayed before the external leaf
gate freeze and again at batch end. Each case checks the small frozen receipt;
this module never replaces that independent raw replay or root authorization.
"""
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import re
import time
import uuid

STATUS='EXTERNAL_FROZEN_FORMAL_GATES_REQUIRED'
MIB=1024**2
TRIPLETS=((1,'steady'),(2,'burst'),(3,'steady'),(1,'burst'),(2,'steady'),(3,'burst'))
ORDER={(1,'steady'):('wait','global','local'),(2,'steady'):('global','local','wait'),
       (3,'steady'):('local','wait','global'),(1,'burst'):('local','global','wait'),
       (2,'burst'):('global','wait','local'),(3,'burst'):('wait','local','global')}


def digest_bytes(raw):return hashlib.sha256(raw).hexdigest()
def is_sha(value):return isinstance(value,str) and re.fullmatch('[0-9a-f]{64}',value) is not None
def load_metadata(path):
    path=Path(path)
    if path.stat().st_size>4*1024**2:raise ValueError('Formal metadata exceeds the bounded4MiB reader')
    raw=path.read_bytes()
    return json.loads(raw),digest_bytes(raw)
def binding_path(binding,path,digest):
    if not is_sha(binding.get('sha256')) or binding['sha256']!=digest or Path(binding['path']).resolve()!=Path(path).resolve():
        raise ValueError('Explicit formal binding path/SHA differs')


def validate_plan(manifest):
    if manifest.get('schema')!='e5-formal-batch-v1' or manifest.get('phase')!='formal' or manifest.get('status')!='FROZEN_FORMAL_INPUTS':
        raise ValueError('A draft or unknown planned manifest cannot enter formal execution')
    if manifest.get('planned_cases')!=18 or manifest.get('formal_launch_authorized') is not True:
        raise ValueError('Original18-cell external formal authorization missing')
    if manifest.get('fixed_workload')!=dict(A_requests=48,A_tokens_per_request=16,B_total_steps=64,C_total_steps=64,A_B_seeds=[20,21,22],C_seeds=[120,121,122]):
        raise ValueError('Original fixed application counts/seeds differ')
    policy=manifest['outcome_policy']
    if policy.get('denominator')!=18 or policy.get('replacements_allowed') is not False or policy.get('automatic_retries_allowed') is not False or policy.get('adaptive_parameters_allowed') is not False or policy.get('unique_attempt_per_case') is not True:
        raise ValueError('Formal original-denominator/no-replacement policy differs')
    cases=manifest['cases'];expected=[]
    for repeat,arrival in TRIPLETS:
        for strategy in ORDER[(repeat,arrival)]:expected.append((repeat,arrival,strategy))
    if len(cases)!=18:raise ValueError('All18 original cases must be retained')
    roots=[];mirrors=[]
    for ordinal,(case,selected) in enumerate(zip(cases,expected),1):
        repeat,arrival,strategy=selected;case_id=f'e5-formal-r{repeat}-{arrival}-{strategy}'
        if (case.get('case_id'),case.get('ordinal'),case.get('repeat'),case.get('arrival'),case.get('strategy'))!=(case_id,ordinal,repeat,arrival,strategy):
            raise ValueError('Original deterministic case identity/order changed')
        if case.get('triplet_id')!=f'r{repeat}-{arrival}' or case.get('triplet_ordinal')!=(ordinal-1)//3+1 or case.get('strategy_position')!=(ordinal-1)%3+1:
            raise ValueError('Original paired triplet labels differ')
        if case['seeds']!={'A':19+repeat,'B':19+repeat,'C':119+repeat}:raise ValueError('Original paired seeds differ')
        root=PurePosixPath(case['root']);mirror=PurePosixPath(case['mirror_root'])
        if root.parent!=PurePosixPath('/home/biubiu/nixie-experiments') or not root.name.startswith('e5-cohort-') or not mirror.is_absolute() or mirror.name!=root.name:
            raise ValueError('Explicit original case root/mirror required')
        roots.append(str(root));mirrors.append(str(mirror))
        if not is_sha(case['profile_sha256']) or case.get('input_freeze_sha256') is not None or case.get('input_freeze_binding')!='external_execution_receipt':
            raise ValueError('Profile is unfrozen or planned manifest contains a future case-freeze cycle')
        if set(case['reference_audits'])!={'A','B','C'}:raise ValueError('Three explicit numerical references required')
        for role,ref in case['reference_audits'].items():
            rid=f'{role}-r{repeat}'+(f'-{arrival}' if role=='A' else '')
            if ref.get('reference_id')!=rid or not ref.get('root') or not is_sha(ref.get('sha256')) or ref.get('audit_file')!=('independent-native-audit-v1.json' if role=='A' else 'independent-native-audit-v3.json'):
                raise ValueError('Reference role/seed/arrival approval binding differs')
    if len(set(roots))!=18 or len(set(mirrors))!=18:raise ValueError('Formal roots/mirrors are not unique')
    return cases


def verify_prior_raw_validation(manifest,gates,freeze,profiles):
    binding=gates['raw_validation_receipt'];receipt,receipt_sha=load_metadata(binding['path'])
    binding_path(binding,binding['path'],receipt_sha)
    checker=binding['checker_sha256']
    if not is_sha(checker) or checker!=receipt.get('checker_sha256') or checker!=manifest['external_bindings'].get('raw_validation_checker_sha256') or checker!=freeze.get('formal_raw_adapter_sha256'):
        raise ValueError('Independent raw adapter SHA lacks equal gate/manifest/case-freeze bindings')
    if receipt.get('schema')!='e5-preformal-raw-validation-v1' or receipt.get('status')!='PASS' or receipt.get('formal_budget_eligible') is not True or receipt.get('errors') or receipt.get('missing') or receipt.get('expected_pilots')!=6 or receipt.get('verified_pilots')!=6 or 'formal_manifest_sha256' in receipt:
        raise ValueError('Independent six-pilot raw validation is absent, failed or cyclic')
    if receipt['identity']!=gates['identity'] or receipt['profile_sha256']!={k:v['sha256'] for k,v in gates['profiles'].items()}:
        raise ValueError('Raw validation final implementation/profile identity differs')
    pilots=receipt['pilot_bindings']
    if pilots!=gates['pilot_bindings'] or len(pilots)!=6 or {(p['repeat'],p['arrival'],p['strategy']) for p in pilots}!={(1,a,s) for a in ('steady','burst') for s in ('wait','global','local')}:
        raise ValueError('Raw validation must bind exactly all six final-profile pilots')
    if len({p['root'] for p in pilots})!=6:raise ValueError('Pilot roots are not unique')
    for pilot in pilots:
        if pilot['profile_sha256']!=gates['profiles'][pilot['arrival']]['sha256'] or any(not is_sha(pilot.get(k)) for k in ('input_freeze_sha256','whole_report_sha256','protocol_report_sha256','startup_report_sha256','restore_report_sha256','budget_report_sha256')):
            raise ValueError('Pilot exact raw audit bindings incomplete')
        case_id=f"e5-pilot-r1-{pilot['arrival']}-{pilot['strategy']}"
        correct=[x for x in gates['correctness_pilots'] if x.get('case_id')==case_id]
        scene=[x for x in gates['scene_pilots'] if x.get('case_id')==case_id]
        if pilot.get('case_id')!=case_id or len(correct)!=1 or len(scene)!=1:
            raise ValueError('Pilot identity is not uniquely shared by raw/correctness/scene evidence')
        if any(correct[0].get(k)!=scene[0].get(k) for k in ('root','path','sha256','checker_sha256')) or correct[0].get('root')!=pilot['root'] or correct[0].get('sha256')!=pilot['whole_report_sha256'] or correct[0].get('checker_sha256')!=manifest['external_bindings']['components']['whole_case_checker']['sha256']:
            raise ValueError('Correctness, scene and raw gate do not bind one exact pilot attempt/report')
    raw_list=receipt['raw_inputs_manifest']
    if not raw_list.get('path') or not is_sha(raw_list.get('sha256')) or type(raw_list.get('count')) is not int or raw_list['count']<=0:
        raise ValueError('Full-batch raw rehash manifest binding missing')
    if not is_sha(receipt.get('selection_sha256')) or receipt['selection_sha256']!=gates.get('selection_sha256') or receipt['budget_summary']!=gates['budget_summary']:
        raise ValueError('Candidate selection and raw budget summary lack exact leaf bindings')
    budget=receipt['budget_summary'];roles=budget['maximum_six_case_role_reservation_bytes'];pair=budget['maximum_six_case_pair_upper_bytes']
    if budget.get('status')!='PASS_ARITHMETIC_FROM_BOUND_RAW_ROWS' or budget.get('expected_pilots')!=6 or budget.get('verified_pilots')!=6 or budget.get('cap_reselected_after_pilots') is not False:
        raise ValueError('Exact six-pilot fixed-budget arithmetic receipt missing')
    if set(roles)!={'A','B','C'} or any(type(x) is not int or x<=0 for x in [pair,*roles.values()]):raise ValueError('Actual managed observations missing')
    fixed=dict(pair_margin_bytes=24*MIB,role_margin_bytes=12*MIB,quota_rounding_bytes=2*MIB,cap_rounding_bytes=8*MIB)
    if budget.get('rule')!=fixed:raise ValueError('Prospective budget margins/alignment changed')
    selection=profiles['steady']['budget_selection']
    if selection!=profiles['burst']['budget_selection'] or any(selection.get(k)!=v for k,v in fixed.items()):raise ValueError('Common original calibration selection differs')
    ceil=lambda x,a:((x+a-1)//a)*a
    quotas={r:ceil(selection['role_reservation_upper_bytes'][r]+12*MIB,2*MIB) for r in roles}
    cap=ceil(max(selection['pair_conservative_upper_bytes']+24*MIB,quotas['A']+max(quotas['B'],quotas['C'])),8*MIB)
    if selection['selected_role_quota_bytes']!=quotas or selection['selected_managed_cap_bytes']!=cap or budget.get('selected_role_quota_bytes')!=quotas or budget.get('selected_managed_cap_bytes')!=cap:
        raise ValueError('Original fixed candidate is not the declared calibration rule result')
    if pair+24*MIB>cap or any(roles[r]+12*MIB>quotas[r] for r in roles):raise ValueError('Final pilot observations exceed the fixed margins; no reselection')
    bounds=budget['migration_cases']
    if len(bounds)!=4 or {(x['arrival'],x['strategy']) for x in bounds}!={(a,s) for a in ('steady','burst') for s in ('global','local')}:
        raise ValueError('Every migration pilot needs its own common-interval deficit/reclaim evidence')
    for bound in bounds:
        lower,payload=(bound[k] for k in ('maximum_counterfactual_ABC_bytes','B_exact_sealed_bytes'))
        if any(type(x) is not int or x<=0 for x in (lower,payload)) or bound.get('qualified_intervals',0)<=0 or bound.get('positive_deficit_lower_bytes')!=lower-cap or not 0<lower-cap<=payload:
            raise ValueError('Per-pilot positive full-resident deficit and complete reclaim/restore fail')
        if budget['selected_SHM_bytes']<=payload+256*MIB:raise ValueError('Strict complete-B SHM reserve fails')
    if budget['minimum_four_case_counterfactual_ABC_lower_bytes']!=min(x['maximum_counterfactual_ABC_bytes'] for x in bounds):raise ValueError('Four-pilot conservative minimum differs')
    for profile in profiles.values():
        if profile['managed_mib']*MIB!=cap or {r:v*MIB for r,v in profile['quota_mib'].items()}!=quotas or profile['shmem_mib']*MIB!=budget['selected_SHM_bytes']:
            raise ValueError('Final profile differs from six-pilot verified budget')
    return dict(status='PASS',scope='HASH_BOUND_SMALL_METADATA_ADMISSION_ONLY',checker_sha256=checker,
        raw_validation_receipt_path=binding['path'],raw_validation_receipt_sha256=receipt_sha,
        raw_inputs_manifest=raw_list,independent_raw_replay_performed_here=False,batch_end_full_raw_rehash_required=True)


def prepare_formal_entry(*,manifest_path,gates_path,case_id,ledger_path,profile_path,input_freeze_path,
                         root,mirror,artifact_dir,repeat,arrival,strategy,training,references,scripts,build,source_sha,sha):
    """Fail before any daemon/worker/claim unless all final gates are genuine.

    Small metadata is checked here; large raw evidence is not silently reread.
    """
    manifest,manifest_sha=load_metadata(manifest_path);cases=validate_plan(manifest)
    selected=[x for x in cases if x['case_id']==case_id]
    if len(selected)!=1:raise ValueError('Exactly one original case must match')
    case=selected[0];ledger=Path(ledger_path).resolve();artifacts=Path(artifact_dir).resolve()
    if ledger!=Path(manifest['execution_ledger_root']).resolve() or not ledger.is_relative_to(artifacts):
        raise ValueError('Execution ledger is outside its frozen artifact location')
    if (case['repeat'],case['arrival'],case['strategy'])!=(repeat,arrival,strategy) or Path(case['root']).resolve()!=Path(root).resolve() or Path(case['mirror_root']).resolve()!=Path(mirror).resolve():
        raise ValueError('CLI attempted to substitute an original cell/root')
    if Path(root).exists() or Path(mirror).exists() or (ledger/(case_id+'.claim.json')).exists() or (ledger/(case_id+'.result.json')).exists():
        raise RuntimeError('Original cell already attempted or its exact root/mirror exists')
    profile,profile_sha=load_metadata(profile_path);freeze,freeze_sha=load_metadata(input_freeze_path)
    if case['profile_sha256']!=profile_sha:raise ValueError('Case final profile SHA differs')
    binding_path(manifest['external_bindings']['profiles'][arrival],profile_path,profile_sha)
    for role,ref in references.items():
        expected=case['reference_audits'][role]
        if (ref['root'],ref['audit_file'],ref['audit_sha256'])!=(expected['root'],expected['audit_file'],expected['sha256']):
            raise ValueError('Case reference differs from frozen same-arrival plan')
    gates,gates_sha=load_metadata(gates_path)
    binding_path(manifest['external_bindings']['preformal_gates'],gates_path,gates_sha)
    if gates.get('schema')!='e5-preformal-gates-v1' or gates.get('status')!='PASS' or 'formal_manifest_sha256' in gates:
        raise ValueError('Preformal leaf gate is missing, failed or creates a manifest cycle')
    if freeze.get('formal_manifest_sha256')!=manifest_sha or freeze.get('formal_gates_sha256')!=gates_sha or freeze.get('formal_case_id')!=case_id:
        raise ValueError('External case freeze does not bind original manifest/gates/case')
    identity=gates['identity']
    exact=dict(controller_sha256=sha(scripts['controller']),worker_sha256=sha(scripts['worker']),
        script_sha256={k:sha(v) for k,v in scripts.items()},
        build_manifest_sha256=freeze['build_manifest_sha256'],source_manifest_sha256=source_sha,binary_sha256=build['binary_sha256'])
    if any(identity.get(k)!=v for k,v in exact.items()):raise ValueError('Preformal gate final implementation/profile identities differ')
    if set(gates['profiles'])!={'steady','burst'}:raise ValueError('One gate must bind both final arrival profiles')
    loaded_profiles={}
    for pattern,binding in gates['profiles'].items():
        value,digest=load_metadata(binding['path']);binding_path(binding,binding['path'],digest)
        binding_path(manifest['external_bindings']['profiles'][pattern],binding['path'],digest)
        loaded_profiles[pattern]=value
    common_keys=('training','managed_mib','quota_mib','shmem_mib','c_arrival_offset_ns','driver_version','restore_policy','scene_policy')
    if any(loaded_profiles['steady'].get(k)!=loaded_profiles['burst'].get(k) for k in common_keys):
        raise ValueError('Two arrival profiles differ in frozen common scientific parameters')
    for planned in cases:
        binding=gates['profiles'][planned['arrival']]
        if binding['sha256']!=planned['profile_sha256'] or binding.get('reference_audits_by_repeat',{}).get(str(planned['repeat']))!=planned['reference_audits']:
            raise ValueError('Aggregate gate does not bind every original case profile/reference')
    selected_profile=gates['profiles'][arrival]
    if selected_profile['cpu_preload']['sha256']!=freeze.get('preload_gate_sha256'):
        raise ValueError('Preformal gate CPU preload binding differs')
    if gates.get('raw_rehash_policy')!='once_before_gate_freeze_and_full_batch_end':
        raise ValueError('Raw replay/final rehash policy differs')
    entries=[gates['budget'],gates['startup_order'],gates['raw_validation_receipt']]
    entries.extend(x['cpu_preload'] for x in gates['profiles'].values())
    for section in ('correctness_pilots','scene_pilots'):
        if not gates.get(section):raise ValueError('Qualified raw pilot section missing: '+section)
        identities=[(x.get('repeat'),x.get('arrival'),x.get('strategy')) for x in gates[section]]
        if len(identities)!=6 or set(identities)!={(1,p,s) for p in ('steady','burst') for s in ('wait','global','local')}:
            raise ValueError('Exactly all6 final-profile repeat1 pilots are required: '+section)
        entries.extend(gates[section])
    for entry in entries:
        # These are bound by the single externally frozen gate. Raw payloads and
        # reports are independently rehashed before gate freeze and at batch end.
        if entry.get('status')!='PASS' or not entry.get('path') or not is_sha(entry.get('sha256')) or not is_sha(entry.get('checker_sha256')):
            raise ValueError('Independent preformal evidence receipt binding differs')
    audit=verify_prior_raw_validation(manifest,gates,freeze,loaded_profiles)
    return dict(schema='e5-formal-attempt-admission-v1',case=case,manifest_path=str(Path(manifest_path).resolve()),
        manifest_sha256=manifest_sha,gates_path=str(Path(gates_path).resolve()),gates_sha256=gates_sha,
        input_freeze_sha256=freeze_sha,profile_sha256=profile_sha,ledger_root=str(ledger),
        session_id=uuid.uuid4().hex,controller_sha256=exact['controller_sha256'],audit=audit)


def exclusive_json(path,value):
    """An immutable claim/result; a partial write remains evidence and blocks reuse."""
    raw=(json.dumps(value,indent=2,sort_keys=True)+'\n').encode()
    descriptor=os.open(path,os.O_CREAT|os.O_EXCL|os.O_WRONLY,0o600)
    with os.fdopen(descriptor,'wb') as stream:stream.write(raw);stream.flush();os.fsync(stream.fileno())
    return digest_bytes(raw)


def claim_formal_case(admission,argv):
    ledger=Path(admission['ledger_root']);ledger.mkdir(parents=True,exist_ok=True)
    case=admission['case'];name=case['case_id']
    if (ledger/(name+'.result.json')).exists() or Path(case['root']).exists() or Path(case['mirror_root']).exists():
        raise RuntimeError('Original cell evidence already exists; no replacement allowed')
    claim={**admission,'schema':'e5-formal-attempt-claim-v1','argv':list(argv),'controller_pid':os.getpid(),
        'claimed_monotonic_ns':time.monotonic_ns(),'claimed_unix_ns':time.time_ns(),'claim_never_deleted':True}
    path=ledger/(name+'.claim.json');digest=exclusive_json(path,claim)
    return dict(path=str(path),sha256=digest,case_id=name)


def record_formal_result(admission,claim,completion_path,sha):
    completion,completion_sha=load_metadata(completion_path)
    if sha(claim['path'])!=claim['sha256']:raise RuntimeError('Immutable claim changed')
    receipt=dict(schema='e5-formal-attempt-result-v1',case_id=admission['case']['case_id'],
        manifest_sha256=admission['manifest_sha256'],input_freeze_sha256=admission['input_freeze_sha256'],
        claim=claim,completion_path=str(completion_path),completion_sha256=completion_sha,
        execution_status=completion['status'],independent_formal_acceptance='PENDING',
        recorded_monotonic_ns=time.monotonic_ns(),recorded_unix_ns=time.time_ns())
    return exclusive_json(Path(admission['ledger_root'])/(claim['case_id']+'.result.json'),receipt)
