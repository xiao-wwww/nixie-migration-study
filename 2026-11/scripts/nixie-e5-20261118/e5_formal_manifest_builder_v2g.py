"""Prepare the fixed E5 plan; final freeze requires all externally bound gates.

Never runs workloads, queries GPUs, selects science, creates claims, or changes
prior artifacts. All outputs use exclusive creation. A leaf gate is older in
the provenance DAG than this manifest; future case freezes stay outside it.
"""
from __future__ import annotations
import argparse
import copy
import hashlib
import json
import os
import re
from pathlib import Path, PurePosixPath

HERE = Path(__file__).resolve().parent
BATCH03_PLAN_FILE='e5-final6-pilot-batch03-plan-v1.json'
BATCH03_PLAN_SHA='3b389ae9e5569dcf97fd5cd4a909a79680c25deaf949880b73d1d8b3fd522276'
TRIPLETS = ((1,'steady'),(2,'burst'),(3,'steady'),(1,'burst'),(2,'steady'),(3,'burst'))
ORDER = {(1,'steady'):('wait','global','local'),(2,'steady'):('global','local','wait'),
         (3,'steady'):('local','wait','global'),(1,'burst'):('local','global','wait'),
         (2,'burst'):('global','wait','local'),(3,'burst'):('wait','local','global')}
PROFILE_FILES = {'steady':'e5-candidate-profile-steady-v1.json',
                 'burst':'e5-candidate-profile-burst-v1.json'}
PROFILE_SHAS = {'steady':'2e7e606880717e9242853366d43d9e73ff8777a7c56540be0eea274b240bc3a8',
                'burst':'f6ad0afb28dcb66a3cc93869b383d760e0cd15e139b9bbf9d2b81cf258e93f03'}
COMPONENTS = ('formal_controller','worker','formal_admission','restore_scheduler',
              'native_checker','role_checker','whole_case_checker','protocol_checker',
              'startup_checker','restore_scene_checker','budget_analyzer',
              'resident_pressure_checker','formal_raw_adapter','raw_validation_checker',
              'core_source_manifest','core_build_manifest','nixie_binary','sidecar_library',
              'cuda_forward_library_manifest')
REHASH_POLICY = 'once_before_gate_freeze_and_full_batch_end'
FORBIDDEN_LEAF_KEYS = {'formal_manifest_sha256','planned_manifest_sha256',
                       'formal_manifest_path','case_input_freeze_sha256'}


def is_sha(value):
    return isinstance(value,str) and re.fullmatch('[0-9a-f]{64}',value) is not None


def local_path(path):
    """Only deterministic /mnt/drive conversion; no discovery or WSL startup."""
    if not isinstance(path,str) or not path:
        raise ValueError('Explicit nonempty path required')
    if not path.startswith('/') and not re.match(r'^[A-Za-z]:[/\\]',path) and not path.startswith('\\\\'):
        raise ValueError('Artifact binding path must be absolute')
    if os.name == 'nt' and re.match(r'^/mnt/[a-z]/',path):
        return Path(path[5].upper()+':/'+path[7:])
    if os.name == 'nt' and path.startswith('/home/'):
        raise ValueError('Final Linux artifact verification must run in Linux; no implicit WSL access')
    return Path(path)


def runtime_path(path):
    absolute=Path(path).resolve().as_posix()
    if re.match(r'^[A-Za-z]:/',absolute):
        return '/mnt/'+absolute[0].lower()+absolute[2:]
    return absolute


def sha(path):
    h=hashlib.sha256()
    with Path(path).open('rb') as stream:
        for block in iter(lambda:stream.read(1024**2),b''):
            h.update(block)
    return h.hexdigest()


def js(path):
    path=Path(path)
    if path.stat().st_size>4*1024**2:
        raise ValueError('Metadata exceeds bounded4MiB read: '+str(path))
    return json.loads(path.read_text(encoding='utf-8-sig'))


def blank():
    return dict(path=None,sha256=None)


def verify_binding(binding):
    if not isinstance(binding,dict) or not binding.get('path') or not is_sha(binding.get('sha256')):
        raise ValueError('Missing explicit final path/SHA binding')
    path=local_path(binding['path'])
    if sha(path)!=binding['sha256']:
        raise ValueError('Bound artifact changed: '+str(path))
    return path


def no_manifest_cycle(value):
    if isinstance(value,dict):
        if FORBIDDEN_LEAF_KEYS.intersection(value):
            raise ValueError('Preformal leaf/receipt contains future formal manifest or freeze binding')
        for child in value.values():
            no_manifest_cycle(child)
    elif isinstance(value,list):
        for child in value:
            no_manifest_cycle(child)


def profile_bindings():
    return {pattern:dict(path=runtime_path(HERE/name),sha256=PROFILE_SHAS[pattern])
            for pattern,name in PROFILE_FILES.items()}


def load_profiles(bindings):
    if set(bindings)!={'steady','burst'}:
        raise ValueError('Exactly the two frozen arrival profiles are required')
    profiles={}
    for pattern,binding in bindings.items():
        if binding.get('sha256')!=PROFILE_SHAS[pattern]:
            raise ValueError('Candidate profile identity changed: '+pattern)
        profile=js(verify_binding(binding))
        if profile['schema']!='e5-cohort-profile-v1' or profile['arrival_pattern']!=pattern:
            raise ValueError('Profile arrival/schema mismatch')
        profiles[pattern]=profile
    common=('training','managed_mib','quota_mib','shmem_mib','c_arrival_offset_ns',
            'driver_version','restore_policy','scene_policy','budget_selection')
    if any(profiles['steady'][key]!=profiles['burst'][key] for key in common):
        raise ValueError('Frozen profiles disagree on common science')
    return profiles


def ref_id(role,repeat,arrival):
    return f'{role}-r{repeat}'+(f'-{arrival}' if role=='A' else '')


def references(profile,repeat,arrival):
    result={}
    for role,ref in profile['native_references'][str(repeat)].items():
        expected='independent-native-audit-v1.json' if role=='A' else 'independent-native-audit-v3.json'
        if ref['audit_file']!=expected or not is_sha(ref['audit_sha256']):
            raise ValueError('Frozen Native approval version/SHA mismatch')
        result[role]=dict(reference_id=ref_id(role,repeat,arrival),root=ref['root'],
                          audit_file=ref['audit_file'],sha256=ref['audit_sha256'])
    if set(result)!={'A','B','C'}:
        raise ValueError('All three role references are required')
    return result


def case_rows(profiles,bindings,mirror_base,pilot=False):
    base=PurePosixPath(mirror_base)
    if not base.is_absolute() or '..' in base.parts:
        raise ValueError('Explicit absolute mirror base without traversal required')
    rows=[]
    triplets=((1,'steady'),(1,'burst')) if pilot else TRIPLETS
    for triplet_number,(repeat,arrival) in enumerate(triplets,1):
        for position,strategy in enumerate(ORDER[(repeat,arrival)],1):
            category='pilot' if pilot else 'formal'
            case_id=f'e5-{category}-r{repeat}-{arrival}-{strategy}'
            root_name=f'e5-cohort-{category}-r{repeat}-{arrival}-{strategy}-'+('03' if pilot else '01')
            rows.append(dict(case_id=case_id,ordinal=len(rows)+1,
                triplet_id=f'r{repeat}-{arrival}',triplet_ordinal=triplet_number,
                strategy_position=position,repeat=repeat,arrival=arrival,strategy=strategy,
                root='/home/biubiu/nixie-experiments/'+root_name,mirror_root=str(base/root_name),
                seeds=dict(A=19+repeat,B=19+repeat,C=119+repeat),
                profile_id=arrival,profile_sha256=bindings[arrival]['sha256'],
                input_freeze_sha256=None,input_freeze_binding='external_execution_receipt',
                reference_audits=references(profiles[arrival],repeat,arrival)))
            if pilot:rows[-1].update(batch_id='batch03',execution_case_id=f'e5-pilot-batch03-r{repeat}-{arrival}-{strategy}')
    return rows


def template_bindings():
    return dict(schema='e5-final-manifest-bindings-v2',
        status='DRAFT_EXPLICIT_BINDINGS_REQUIRED',profiles=profile_bindings(),
        components={name:blank() for name in COMPONENTS},preformal_gates=blank(),
        raw_validation_checker_sha256=None,
        mirror_base=runtime_path(HERE),
        execution_ledger_root=runtime_path(HERE/'e5-formal-execution-ledger-01'),
        instructions='Fill exact reviewed artifacts only. No newest-file lookup. '
            'Leaf gate and raw validation receipt precede planned manifest and contain no formal manifest SHA. '
            'Final freeze rehashes every explicit small binding; full raw rehash is delegated to the prior certified receipt and batch-end gate.')


def validate_evidence_binding(binding):
    if binding.get('status')!='PASS' or not is_sha(binding.get('checker_sha256')):
        raise ValueError('Preformal evidence binding is not a final PASS')
    report=js(verify_binding(binding))
    if report.get('checker_sha256')!=binding['checker_sha256']:
        raise ValueError('Evidence checker identity mismatch')
    if report.get('status') not in ('PASS','PASS_RAW_RESIDENT_BOUND'):
        raise ValueError('Bound evidence report is not an accepted PASS schema/status')
    if report.get('errors') or report.get('missing'):
        raise ValueError('Bound evidence contains failures/missing data')
    return report


def validate_preload_binding(bound,identity,whole_checker_sha):
    """Keep the runtime CPU gate identity distinct from its independent approval."""
    binding=bound['cpu_preload']
    if binding.get('status')!='PASS' or binding.get('checker_sha256')!=identity['controller_sha256']:
        raise ValueError('CPU preload runtime gate must bind its actual controller')
    gate=js(verify_binding(binding))
    if gate.get('schema')!='e5-cpu-preload-gate-v1' or gate.get('status')!='PASS' or gate.get('formal_cases')!=0 or gate.get('cleanup',{}).get('status')!='PASS':
        raise ValueError('CPU preload runtime gate schema/status/cleanup differs')
    for key in ('controller_sha256','worker_sha256','source_manifest_sha256','build_manifest_sha256','binary_sha256'):
        if gate.get(key)!=identity[key]:raise ValueError('CPU preload implementation differs: '+key)
    if gate.get('profile_sha256')!=bound['sha256'] or not is_sha(gate.get('input_freeze_sha256')):
        raise ValueError('CPU preload profile/input freeze differs')
    approval=validate_evidence_binding(bound['cpu_preload_independent_audit'])
    if approval.get('schema')!='e5-whole-case-independent-audit-v10' or approval.get('phase')!='cpu_preload' or approval.get('scope')!='CPU_PRELOAD_ONLY' or approval.get('checker_sha256')!=whole_checker_sha or approval.get('executed_hard_gates_passed') is not True:
        raise ValueError('Independent CPU preload approval must use the final whole checker')
    expected={'cpu-preload-gate.json':binding['sha256'],'profile.json':bound['sha256'],'input-freeze.json':gate['input_freeze_sha256']}
    if any(approval.get('inputs_sha256',{}).get(name)!=digest for name,digest in expected.items()):
        raise ValueError('Independent CPU preload approval certifies different raw gate/profile/inputs')
    return gate


def validate_pilot_report_join(correctness, scene, raw_pilots, whole_checker_sha):
    """Same identity/root is insufficient: both gates must certify one exact report."""
    def index(rows):
        result={row['case_id']:row for row in rows}
        if len(rows)!=6 or len(result)!=6:
            raise ValueError('Exact six unique pilot reports required')
        return result
    a,b,c=index(correctness),index(scene),index(raw_pilots)
    if set(a)!=set(b) or set(a)!=set(c):
        raise ValueError('Pilot report sections refer to different cells')
    for case_id,row in a.items():
        if any(row.get(k)!=b[case_id].get(k) for k in ('root','path','sha256','checker_sha256')):
            raise ValueError('Correctness/scene must bind identical whole-case report')
        if row.get('checker_sha256')!=whole_checker_sha or not is_sha(whole_checker_sha):
            raise ValueError('Pilot whole-case checker differs from frozen component')
        if c[case_id].get('root')!=row.get('root') or c[case_id].get('whole_report_sha256')!=row.get('sha256'):
            raise ValueError('Raw receipt pilot whole-report SHA differs from leaf')


def validate_leaf_receipt_join(gate, raw, whole_checker_sha):
    """The one leaf and prior replay receipt must certify the identical batch."""
    for key in ('pilot_bindings','selection_sha256','budget_summary'):
        if key not in gate or key not in raw or gate[key] != raw[key]:
            raise ValueError('Leaf/raw receipt exact binding differs: '+key)
    if raw.get('dependency_sha256',{}).get('e5_cohort_audit_v10.py') != whole_checker_sha or not is_sha(whole_checker_sha):
        raise ValueError('Raw replay whole-case dependency differs from final checker')


def validate_batch03_join(gate,raw):
    """Both gates must cover every fresh execution in one predeclared batch."""
    plan_path=HERE/BATCH03_PLAN_FILE
    if sha(plan_path)!=BATCH03_PLAN_SHA:raise ValueError('Prospective batch03 plan changed')
    plan=js(plan_path)
    expected_binding=dict(path=runtime_path(plan_path),sha256=BATCH03_PLAN_SHA)
    if any(value.get('batch_id')!='batch03' or value.get('pilot_plan')!=expected_binding for value in (gate,raw)):
        raise ValueError('Leaf/raw receipt must bind the exact prospective batch03 plan')
    for key in ('prior_batches_preserved','external_host_admission_policy'):
        if gate.get(key)!=plan[key] or raw.get(key)!=plan[key]:
            raise ValueError('Batch03 preserved history or host-admission policy differs: '+key)
    if gate.get('host_admission_bindings')!=raw.get('host_admission_bindings') or not isinstance(raw.get('host_admission_bindings'),list):
        raise ValueError('Leaf/raw host-admission evidence bindings differ')
    expected={row['case_id']:row for row in plan['cases']}
    if len(expected)!=6:raise ValueError('Frozen batch03 denominator differs')
    for rows in (gate['correctness_pilots'],gate['scene_pilots'],raw['pilot_bindings']):
        if len(rows)!=6 or len({row['case_id'] for row in rows})!=6 or {row['case_id'] for row in rows}!=set(expected):
            raise ValueError('Batch03 omits or duplicates an original logical cell')
        for row in rows:
            source=expected[row['case_id']]
            if any(row.get(key)!=source[key] for key in ('batch_id','execution_case_id','root','repeat','arrival','strategy')):
                raise ValueError('Batch03 evidence reuses or substitutes a different physical execution')
    hosts=raw['host_admission_bindings']
    if len(hosts)!=6 or len({row['case_id'] for row in hosts})!=6 or {row['case_id'] for row in hosts}!=set(expected):
        raise ValueError('Batch03 host-admission evidence must bind all six physical executions')
    for row in hosts:
        if any(row.get(key)!=expected[row['case_id']][key] for key in ('batch_id','execution_case_id','root')):
            raise ValueError('Host-admission evidence belongs to another execution')
    for key in ('script_sha256','build_manifest_sha256','source_manifest_sha256','binary_sha256'):
        if gate['identity'][key]!=plan['runtime_identity'][key]:raise ValueError('Batch03 runtime identity differs from prospective plan')


def verify_leaf_gate(binding,components,profiles,profile_paths,raw_checker_sha):
    gate=js(verify_binding(binding));no_manifest_cycle(gate)
    if gate.get('schema')!='e5-preformal-gates-v1' or gate.get('status')!='PASS':
        raise ValueError('Exactly one genuine final6 preformal leaf PASS is required')
    identity=dict(controller_sha256=components['formal_controller']['sha256'],
        worker_sha256=components['worker']['sha256'],build_manifest_sha256=components['core_build_manifest']['sha256'],
        source_manifest_sha256=components['core_source_manifest']['sha256'],
        binary_sha256={'nixie':components['nixie_binary']['sha256'],
                       'libnixiesidecar.so':components['sidecar_library']['sha256']},
        script_sha256={script:components[component]['sha256'] for script,component in {
            'controller':'formal_controller','worker':'worker','role_checker':'role_checker',
            'native_checker':'native_checker','formal_admission':'formal_admission',
            'restore_scheduler':'restore_scheduler'}.items()})
    if gate.get('identity')!=identity or gate.get('raw_rehash_policy')!=REHASH_POLICY:
        raise ValueError('Leaf identity or prior/final raw-rehash policy differs')
    if set(gate.get('profiles',{}))!={'steady','burst'}:
        raise ValueError('Leaf must cover both exact profiles')
    for pattern in ('steady','burst'):
        bound=gate['profiles'][pattern]
        if {k:bound.get(k) for k in ('path','sha256')}!=profile_paths[pattern]:
            raise ValueError('Leaf profile path/SHA differs')
        expected={str(repeat):references(profiles[pattern],repeat,pattern) for repeat in (1,2,3)}
        if bound.get('reference_audits_by_repeat')!=expected:
            raise ValueError('Leaf does not bind every exact Native role/seed/arrival reference')
        validate_preload_binding(bound,identity,components['whole_case_checker']['sha256'])
    expected_cells={(1,pattern,strategy) for pattern in ('steady','burst') for strategy in ('wait','global','local')}
    pilot_keys=None
    for section in ('correctness_pilots','scene_pilots'):
        entries=gate.get(section,[])
        if len(entries)!=6 or {(e.get('repeat'),e.get('arrival'),e.get('strategy')) for e in entries}!=expected_cells:
            raise ValueError('Leaf loses or replaces original6 pilots: '+section)
        keys=[]
        for entry in entries:
            expected_id=f"e5-pilot-r1-{entry['arrival']}-{entry['strategy']}"
            expected_root='/home/biubiu/nixie-experiments/'+f"e5-cohort-pilot-r1-{entry['arrival']}-{entry['strategy']}-03"
            if entry.get('case_id')!=expected_id or entry.get('root')!=expected_root:
                raise ValueError('Pilot identity/root missing')
            validate_evidence_binding(entry)
            keys.append((entry['case_id'],entry['root']))
        if pilot_keys is not None and sorted(keys)!=pilot_keys:
            raise ValueError('Correctness and scene sections refer to different attempts')
        pilot_keys=sorted(keys)
    validate_evidence_binding(gate['budget'])
    validate_evidence_binding(gate['startup_order'])
    raw=validate_evidence_binding(gate['raw_validation_receipt']);no_manifest_cycle(raw)
    validate_leaf_receipt_join(gate,raw,components['whole_case_checker']['sha256'])
    validate_batch03_join(gate,raw)
    if raw.get('schema')!='e5-preformal-raw-validation-v1' or raw.get('formal_budget_eligible') is not True:
        raise ValueError('Missing independently replayed raw final6 budget/scene receipt')
    if raw.get('expected_pilots')!=6 or raw.get('verified_pilots')!=6 or raw.get('identity')!=identity:
        raise ValueError('Raw receipt denominator/identity mismatch')
    if raw.get('profile_sha256')!=PROFILE_SHAS or raw.get('checker_sha256')!=raw_checker_sha:
        raise ValueError('Raw receipt profile/checker mismatch')
    if not is_sha(raw.get('selection_sha256')) or not raw.get('budget_summary'):
        raise ValueError('Raw receipt lacks fixed selection/budget proof')
    manifest=raw.get('raw_inputs_manifest',{})
    if type(manifest.get('count')) is not int or manifest['count']<=0:
        raise ValueError('Raw receipt input manifest/count missing')
    verify_binding(manifest)
    if len(raw.get('pilot_bindings',[]))!=6:
        raise ValueError('Raw receipt does not bind all6 original attempts')
    raw_cells=sorted((e.get('case_id'),e.get('root')) for e in raw['pilot_bindings'])
    if raw_cells!=pilot_keys:
        raise ValueError('Raw receipt pilot identities differ from leaf')
    validate_pilot_report_join(gate['correctness_pilots'],gate['scene_pilots'],
                               raw['pilot_bindings'],components['whole_case_checker']['sha256'])
    return gate


def build(bindings,final=False,pilot=False):
    if bindings.get('schema')!='e5-final-manifest-bindings-v2':
        raise ValueError('Unknown explicit binding input schema')
    profiles=load_profiles(bindings['profiles'])
    cases=case_rows(profiles,bindings['profiles'],bindings['mirror_base'],pilot)
    unresolved=[]
    components=bindings.get('components',{})
    for name in COMPONENTS:
        item=components.get(name,{})
        if not item.get('path') or not is_sha(item.get('sha256')):
            unresolved.append('MISSING_COMPONENT:'+name)
        elif final:
            verify_binding(item)
    if not bindings.get('preformal_gates',{}).get('path') or not is_sha(bindings.get('preformal_gates',{}).get('sha256')):
        unresolved.append('MISSING_SINGLE_FINAL6_LEAF_GATE')
    raw_sha=bindings.get('raw_validation_checker_sha256')
    if not is_sha(raw_sha):
        unresolved.append('MISSING_RAW_VALIDATION_CHECKER')
    elif components.get('raw_validation_checker',{}).get('sha256')!=raw_sha:
        raise ValueError('Raw validation checker component/SHA mismatch')
    if final and pilot:
        raise ValueError('Pilot template cannot authorize formal execution')
    if final:
        if unresolved:
            raise ValueError('FINAL_REFUSED: '+';'.join(unresolved))
        verify_leaf_gate(bindings['preformal_gates'],components,profiles,bindings['profiles'],raw_sha)
        for profile in profiles.values():
            for repeat in (1,2,3):
                for ref in references(profile,repeat,profile['arrival_pattern']).values():
                    report=js(verify_binding(dict(path=str(PurePosixPath(ref['root'])/ref['audit_file']),sha256=ref['sha256'])))
                    if report.get('status')!='PASS' or report.get('reference_eligible') is not True or report.get('errors') or report.get('missing'):
                        raise ValueError('Native numerical reference is no longer eligible')
    denominator=6 if pilot else 18
    result=dict(schema='e5-final6-pilot-plan-v1' if pilot else 'e5-formal-batch-v1',
        phase='pilot' if pilot else 'formal',status='FROZEN_FORMAL_INPUTS' if final else 'DRAFT_PENDING_FINAL_BINDINGS',
        formal_launch_authorized=final,formal_eligible=final,planned_cases=denominator,formal_cases_completed=0,
        execution_ledger_root=bindings['execution_ledger_root'],
        builder=dict(file=Path(__file__).name,sha256=sha(__file__)),
        fixed_workload=dict(A_requests=48,A_tokens_per_request=16,B_total_steps=64,C_total_steps=64,
            A_B_seeds=[20] if pilot else [20,21,22],C_seeds=[120] if pilot else [120,121,122]),
        order_policy=dict(name='deterministic_balanced_triplets_v1',randomized=False,
            triplet_order=['r1-steady','r1-burst'] if pilot else [f'r{r}-{p}' for r,p in TRIPLETS],
            limitations='Preserves original deterministic order; not randomized or a guarantee against temporal/carryover effects.'),
        scientific_parameters_source='Exact two pre-frozen profile bytes; this builder selects no values.',
        measurement_policy=dict(cohort='correctness_instrumented_v1',
            C_release_requires_exit0_registry_drain_and_numerical_PASS=True,
            migration_restore_policy=profiles['steady']['restore_policy'],
            formal_pending_scene_policy=profiles['steady']['scene_policy'],
            all_added_B_hold_reported=True,pure_uninstrumented_service_performance_claim=False),
        external_bindings=dict(components=copy.deepcopy(components),profiles=copy.deepcopy(bindings['profiles']),
            preformal_gates=copy.deepcopy(bindings['preformal_gates']),raw_validation_checker_sha256=raw_sha),
        provenance_dag=dict(preformal_leaf='All6 actual pilots/raw replay first; leaf and receipt contain no formal manifest SHA.',
            planned_manifest='Binds exact leaf raw SHA and fixed cases; contains no future case freeze/claim/result SHA.',
            case_input_freeze='Created afterward; binds formal_manifest_sha256/formal_gates_sha256/formal_case_id/formal_raw_adapter_sha256.',
            permanent_claim='External O_EXCL claim before any launch; never deleted, including failed attempts.',
            result_receipt='Separate immutable receipt afterward; no update to the frozen planned manifest.'),
        outcome_policy=dict(denominator=denominator,replacements_allowed=False,automatic_retries_allowed=False,
            adaptive_parameters_allowed=False,attempted_results_immutable=True,unique_attempt_per_case=True,
            hard_failure_action='Stop dependent batch on any execution/numerical/protocol/resource/ownership/cleanup failure or unknown classification.',
            scene_missing_action='Retain NOT_COVERED in original denominator; no replacement/reselection/arrival changes. All6 pilot PASS required before formal freeze.',
            join_rule='Left join receipts to every original planned cell; absent receipts remain UNEXECUTED.',
            initial_outcomes={row['case_id']:'UNEXECUTED' for row in cases}),
        case_root_rule='All declared root/mirror/claim/result paths must be absent at unique admission. No renamed or replacement attempts.',
        unresolved_gates=unresolved,cases=cases)
    validate_case_matrix(result,profiles,bindings['profiles'],bindings['mirror_base'],pilot)
    return result


def validate_case_matrix(result,profiles,profiles_bound,mirror_base,pilot=False):
    expected=case_rows(profiles,profiles_bound,mirror_base,pilot)
    if result['cases']!=expected or result['planned_cases']!=(6 if pilot else 18):
        raise ValueError('Original case order/identity/seed/profile/reference/root matrix changed')
    if len({c['root'] for c in expected})!=len(expected) or len({c['mirror_root'] for c in expected})!=len(expected):
        raise ValueError('Case root/mirror identities must be unique')
    if any(c['input_freeze_sha256'] is not None for c in expected):
        raise ValueError('Future freeze hash cycle')


def exclusive_json(path,value):
    with Path(path).open('x',encoding='utf-8',newline='\n') as stream:
        json.dump(value,stream,indent=2,ensure_ascii=False)
        stream.write('\n')
        stream.flush()
        os.fsync(stream.fileno())


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--bindings',type=Path)
    parser.add_argument('--output',type=Path,required=True)
    parser.add_argument('--kind',choices=('bindings-template','pilot-template','formal'),default='formal')
    parser.add_argument('--final',action='store_true')
    args=parser.parse_args()
    if args.kind=='bindings-template':
        if args.final or args.bindings:
            parser.error('Binding template cannot be FINAL or consume an existing binding')
        value=template_bindings()
    else:
        binding=js(args.bindings) if args.bindings else template_bindings()
        value=build(binding,final=args.final,pilot=args.kind=='pilot-template')
    exclusive_json(args.output,value)
    print(json.dumps(dict(status=value['status'],output=str(args.output),
                          formal_launch_authorized=value.get('formal_launch_authorized',False))))


if __name__=='__main__':
    main()
