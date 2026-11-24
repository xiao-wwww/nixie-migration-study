"""Unexecuted E5 formal admission draft. No budget/scene adapter is frozen.

This module cannot approve a run. Structural checks and immutable-attempt I/O
are prepared for review, but require_raw_adapter always refuses admission.
"""
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import re
import time
import uuid

STATUS='DRAFT_EXECUTION_DISABLED'
FORMAL_ADAPTER_FILE=None
FORMAL_ADAPTER_SHA256=None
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
            if ref.get('reference_id')!=rid or not ref.get('root') or not is_sha(ref.get('sha256')) or ref.get('audit_file') not in ('independent-native-audit-v1.json','independent-native-audit-v2.json'):
                raise ValueError('Reference role/seed/arrival approval binding differs')
    if len(set(roots))!=18 or len(set(mirrors))!=18:raise ValueError('Formal roots/mirrors are not unique')
    return cases


def require_raw_adapter(*,manifest_path,gates_path,case_id,profile_path,input_freeze_path):
    # The final6 pilots are independently replayed once BEFORE the gate freeze;
    # each formal case checks the small frozen gate, not all pilot payloads.
    # All raw inputs are rehashed again at batch end. This required adapter must
    # verify that exact staged policy and the prior replay receipt/provenance.
    if FORMAL_ADAPTER_FILE is None or not is_sha(FORMAL_ADAPTER_SHA256):
        raise RuntimeError('FORMAL_RAW_BUDGET_AND_SCENE_ADAPTER_NOT_YET_FROZEN')
    raise RuntimeError('DRAFT_EXECUTION_DISABLED: independent adapter integration is not implemented or reviewed')


def prepare_formal_entry(*,manifest_path,gates_path,case_id,ledger_path,profile_path,input_freeze_path,
                         root,mirror,artifact_dir,repeat,arrival,strategy,training,references,scripts,build,source_sha,sha):
    """Fail before any daemon/worker/claim unless all final gates are genuine.

    The structural checks are necessary but not sufficient. This draft always
    reaches a mandatory refusal at require_raw_adapter, never an approval.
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
        build_manifest_sha256=freeze['build_manifest_sha256'],source_manifest_sha256=source_sha,binary_sha256=build['binary_sha256'])
    if any(identity.get(k)!=v for k,v in exact.items()):raise ValueError('Preformal gate final implementation/profile identities differ')
    if set(gates['profiles'])!={'steady','burst'}:raise ValueError('One gate must bind both final arrival profiles')
    loaded_profiles={}
    for pattern,binding in gates['profiles'].items():
        value,digest=load_metadata(binding['path']);binding_path(binding,binding['path'],digest)
        binding_path(manifest['external_bindings']['profiles'][pattern],binding['path'],digest)
        loaded_profiles[pattern]=value
    common_keys=('training','managed_mib','quota_mib','shmem_mib','c_arrival_offset_ns','driver_version')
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
    audit=require_raw_adapter(manifest_path=manifest_path,gates_path=gates_path,case_id=case_id,
        profile_path=profile_path,input_freeze_path=input_freeze_path)
    if audit.get('status')!='PASS' or audit.get('formal_admission_eligible') is not True or audit.get('errors') or audit.get('missing') or audit.get('checker_sha256')!=FORMAL_ADAPTER_SHA256:
        raise RuntimeError('Independent raw formal admission refused')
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
