"""Read-only audit of the exact six reused A plus six fresh W1024 B/C references."""
import hashlib
import json
from pathlib import Path

HERE = Path(__file__).resolve().parent
OLD_WORKER = '0dfb48ac2c423dc00f12896226adae0f225d1f26800a03d3e6ad5867f9e48648'
NEW_WORKER = '890bf7eb8fd03fed0ac261ee742bd20bf3c36a005f45dbf91b6f94b88ee89d72'
OLD_CONTROLLER = '6d2647d7da115fb19dfe62601d69b895690e83cde0846a329bf3c63cdea01dc0'
NEW_CONTROLLER = 'a617dbcdd8d562d2391155a373cfbb2a2cf9edf3fc1a4f7325138cf0a340e377'
CHECKERS = {1:'549fd85ed0d4d8fdd20e81eb5432f50c10b446ce876884976eafc599f8ffdcdf',
            3:'71b9d2993c5b1367e4924189fdf566f9113297fe90951b55357a1cfc4e2bdfcb'}
GATE_SHA = '79405c1e7dae7125b83f422635f4f056173eb5bedbab73f0fa7e78e01ba74af0'

def sha(path):
    digest=hashlib.sha256()
    with Path(path).open('rb') as stream:
        for block in iter(lambda:stream.read(1024**2),b''):digest.update(block)
    return digest.hexdigest()

def js(path):return json.loads(Path(path).read_text(encoding='utf-8-sig'))

def main():
    errors=[]; inputs={}; rows=[]
    def need(value,code,detail=None):
        if not value:errors.append({'code':code,'detail':detail})
    def record(name):
        inputs[name]=sha(HERE/name)
        return js(HERE/name)
    gate=record('native-A-worker-equivalence-gate-v2.json')
    need(inputs['native-A-worker-equivalence-gate-v2.json']==GATE_SHA and gate['status']=='PASS'
         and gate['candidate_worker_sha256']==NEW_WORKER and gate['reference_worker_sha256']==OLD_WORKER,'EQUIVALENCE_GATE_BINDING')
    old=(HERE/'e5_app_worker.py').read_bytes();new=(HERE/'e5_app_worker_v3.py').read_bytes()
    need(sha(HERE/'e5_app_worker.py')==OLD_WORKER and sha(HERE/'e5_app_worker_v3.py')==NEW_WORKER
         and old.count(b'width not in (4096,6144,8192)')==1
         and old.replace(b'width not in (4096,6144,8192)',b'width not in (1024,2048,4096,6144,8192)')==new,'SOLE_WORKER_BYTE_CHANGE')
    bindings={}; histories=[]; unlaunched=[]
    for stem,version in [('r1',1),('remaining',1)]:
        manifest_name=f'native-w1024-{stem}-inputs-v{version}.json'
        progress_name=f'native-w1024-{stem}-progress-v{version}.json'
        manifest=record(manifest_name);progress=record(progress_name)
        need(progress['manifest_sha256']==inputs[manifest_name],'EXTERNAL_PROGRESS_MANIFEST_HASH',progress_name)
        for name,digest in manifest['files'].items():need(sha(HERE/name)==digest,'EXTERNAL_SCRIPT_CHANGED',name)
        histories.append({'manifest':manifest_name,'manifest_sha256':inputs[manifest_name],
                          'progress':progress_name,'progress_sha256':inputs[progress_name],
                          'original_status':progress['status'],'planned':progress['planned']})
        planned={item['root']:item for item in manifest['cases']}
        for item in progress['records']:
            need(item['root'] in planned,'UNPLANNED_REFERENCE_RECORD',item['root'])
            if 'execution_exit' not in item:
                unlaunched.append({'source':progress_name,**item});continue
            need(item['root'] not in bindings,'DUPLICATE_EXECUTED_REFERENCE',item['root'])
            need(item['execution_exit']==item['audit_exit']==0 and item['audit_status']=='PASS' and item['reference_eligible'] is True,'REFERENCE_EXECUTION_APPROVAL',item['root'])
            bindings[item['root']]={'manifest':manifest_name,'manifest_sha256':inputs[manifest_name],
                                    'progress':progress_name,'approval_sha256':item['audit_sha256']}
    old_summary=record('native-reference-summary-v1.json')
    record('native-reference-summary-w2048-v1.json')
    waitfile='native-w1024-remaining-outer-waits-v2.jsonl'
    if (HERE/waitfile).exists():inputs[waitfile]=sha(HERE/waitfile)
    fixed=[{'role':'A',**item} for item in gate['approved_references']]
    fixed += [dict(role=role,repeat=repeat,seed=(19 if role=='B' else 119)+repeat,
                   arrival='steady',root=f'e5-native-{role.lower()}-w1024-r{repeat}-01',
                   audit_file='independent-native-audit-v3.json')
              for repeat in (1,2,3) for role in ('B','C')]
    need(len(fixed)==12 and len({item['root'] for item in fixed})==12 and len(bindings)==6,'FIXED_TWELVE_REFERENCE_DENOMINATOR')
    total_hashed=0
    for item in fixed:
        root=HERE/item['root'];role=item['role'];version=1 if role=='A' else 3
        approval=js(root/item['audit_file']);approval_sha=sha(root/item['audit_file'])
        expected=item['audit_sha256'] if role=='A' else bindings[item['root']]['approval_sha256']
        need(approval_sha==expected and approval['schema']==f'e5-native-independent-audit-v{version}'
             and approval['checker_sha256']==CHECKERS[version] and approval['status']=='PASS'
             and approval['reference_eligible'] is True and approval['role']==role
             and not approval['errors'] and not approval['missing'],'EXACT_NATIVE_APPROVAL',item['root'])
        verified=0;changed=[]
        for relative,digest in approval['inputs_sha256'].items():
            path=(root/relative).resolve()
            need(path.is_relative_to(root.resolve()),'UNSAFE_REFERENCE_INPUT',relative)
            if not path.is_relative_to(root.resolve()):continue
            if sha(path)!=digest:changed.append(relative)
            verified+=1
        need(not changed,'APPROVED_RAW_INPUT_CHANGED',{'root':item['root'],'files':changed})
        total_hashed+=verified
        design=js(root/'design.json');profile=js(root/role/'numerical-profile.json')
        need(design['role']==role and design['repeat']==item['repeat'] and design['seeds'][role]==item['seed']
             and design['training']['width']==(4096 if role=='A' else 1024)
             and design['A']['arrival']==item['arrival'],'REFERENCE_IDENTITY',item['root'])
        worker='e5_app_worker.py' if role=='A' else 'e5_app_worker_v3.py'
        controller='e5_native_case.py' if role=='A' else 'e5_native_case_v3.py'
        need(approval['inputs_sha256']['scripts-snapshot/'+worker]==(OLD_WORKER if role=='A' else NEW_WORKER)
             and approval['inputs_sha256']['scripts-snapshot/'+controller]==(OLD_CONTROLLER if role=='A' else NEW_CONTROLLER),'REFERENCE_SCRIPT_IDENTITY',item['root'])
        profile_sha=sha(root/role/'numerical-profile.json')
        need(profile['role']==role and profile['seed']==item['seed'] and profile_sha==approval['details']['numerical_profile_sha256'],'REFERENCE_NUMERICAL_PROFILE',item['root'])
        if role=='A':need(profile_sha==item['numerical_profile_sha256'],'A_EQUIVALENCE_PROFILE',item['root'])
        rows.append(dict(root=item['root'],role=role,repeat=item['repeat'],seed=item['seed'],arrival=item['arrival'],
                         source_training_width=design['training']['width'],audit_file=item['audit_file'],audit_sha256=approval_sha,
                         checker_sha256=CHECKERS[version],numerical_profile_sha256=profile_sha,approved_raw_files_rehashed=verified,
                         approved_raw_inputs_unchanged=not changed,reference_eligible=approval['reference_eligible'],
                         classification='REUSED_A_NUMERICAL_ONLY_EXACT_EQUIVALENCE' if role=='A' else 'NEW_W1024_TRAINING_REFERENCE',
                         execution_input_binding={'equivalence_gate_sha256':GATE_SHA} if role=='A' else bindings[item['root']]))
    output=dict(schema='e5-native-reference-set-w1024-independent-summary-v1',status='FAIL' if errors else 'PASS',
                expected_references=12,approved_references=len(rows),reused_A=6,new_width1024_BC=6,
                approved_raw_files_rehashed=total_hashed,errors=errors,references=rows,
                external_inputs_sha256=inputs,execution_histories=histories,prelaunch_resource_stop_records=unlaunched,
                original_W4096_summary_preserved=True,original_W4096_reference_set_not_replaced=True,
                formal_E5_eligible=False,checker_sha256=sha(__file__),
                limits=['A reuse authorizes numerical truth only, not prior timing or memory as current feasibility.',
                        'B/C W4096 approvals are not used as W1024 numerical references.',
                        'Complete state tensor digests are approved reference values; tensor payload bytes were not saved.',
                        'Resource stops before launch remain separate records; continuation executes only never-launched roots.'])
    (HERE/'native-reference-summary-w1024-v1.json').write_text(json.dumps(output,indent=2)+'\n',encoding='utf-8')
    print(json.dumps({key:output[key] for key in ('status','expected_references','approved_references','approved_raw_files_rehashed','errors')}))
    return 0 if not errors else 1

if __name__=='__main__':raise SystemExit(main())
