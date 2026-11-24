"""Narrow byte/AST proof for reusing only six unchanged-role-A numeric references."""
import ast
import hashlib
import json
from pathlib import Path

HERE=Path(__file__).resolve().parent
OLD_SHA='0dfb48ac2c423dc00f12896226adae0f225d1f26800a03d3e6ad5867f9e48648'
NEW_SHA='890bf7eb8fd03fed0ac261ee742bd20bf3c36a005f45dbf91b6f94b88ee89d72'
OLD_GUARD=b'width not in (4096,6144,8192)'
NEW_GUARD=b'width not in (1024,2048,4096,6144,8192)'
NATIVE_V1_SHA='549fd85ed0d4d8fdd20e81eb5432f50c10b446ce876884976eafc599f8ffdcdf'


def digest(data):return hashlib.sha256(data).hexdigest()
def load(path):return json.loads(Path(path).read_text(encoding='utf-8-sig'))


def verify_worker_equivalence(old,new):
    errors=[]
    if digest(old)!=OLD_SHA or digest(new)!=NEW_SHA:errors.append('EXACT_APPROVED_WORKER_HASH_PAIR_REQUIRED')
    if old.count(OLD_GUARD)!=1 or new.count(NEW_GUARD)!=1 or old.replace(OLD_GUARD,NEW_GUARD,1)!=new:
        errors.append('CHANGE_NOT_SOLE_TRAINING_WIDTH_ADMISSION_LITERAL')
    normalized=new.replace(NEW_GUARD,OLD_GUARD,1)
    if ast.dump(ast.parse(old),include_attributes=False)!=ast.dump(ast.parse(normalized),include_attributes=False):errors.append('NORMALIZED_COMPLETE_AST_DIFFERS')
    tree=ast.parse(old)
    a_blocks=[node for node in ast.walk(tree) if isinstance(node,ast.If) and ast.unparse(node.test)=="args.role == 'A'"]
    profile_updates=[node for node in a_blocks if any('numerical_profile.update' in ast.unparse(x) for x in node.body)]
    if len(profile_updates)!=1 or 'width' in {n.id for x in profile_updates[0].body for n in ast.walk(x) if isinstance(n,ast.Name)}:
        errors.append('A_PROFILE_WIDTH_INDEPENDENCE_NOT_ESTABLISHED')
    return dict(errors=errors,old_worker_sha256=digest(old),new_worker_sha256=digest(new),
        sole_byte_change=dict(before=OLD_GUARD.decode(),after=NEW_GUARD.decode()),normalized_complete_AST_equal=not errors,
        role_A_branch_AST_sha256=[digest(ast.dump(ast.Module(body=n.body,type_ignores=[]),include_attributes=False).encode()) for n in a_blocks],
        valid_scope='Role A model/tokenizer/inputs/warmup/48x16 greedy compute/logit collection/flags/barriers unchanged; both selected width values pass their respective guard.')


def build_gate():
    old=(HERE/'e5_app_worker.py').read_bytes();new=(HERE/'e5_app_worker_v3.py').read_bytes();proof=verify_worker_equivalence(old,new);errors=list(proof['errors'])
    summary=load(HERE/'native-reference-summary-v1.json');selected=[r for r in summary['rows'] if r['role']=='A'];records=[]
    if {(r['repeat'],r['arrival']) for r in selected}!={(r,a) for r in (1,2,3) for a in ('steady','burst')} or len(selected)!=6:errors.append('EXACT_SIX_A_REFERENCE_DENOMINATOR')
    for row in selected:
        root=HERE/row['root'];approval_path=root/'independent-native-audit-v1.json';approval=load(approval_path);design=load(root/'design.json');profile_path=root/'A/numerical-profile.json';profile=load(profile_path)
        if digest(approval_path.read_bytes())!=row['audit_sha256'] or approval['schema']!='e5-native-independent-audit-v1' or approval['status']!='PASS' or approval['reference_eligible'] is not True or approval['errors'] or approval['missing'] or approval['checker_sha256']!=NATIVE_V1_SHA:
            errors.append('UNAPPROVED_NATIVE_A:'+row['root'])
        if design['script_sha256']['worker']!=OLD_SHA or profile['role']!='A' or profile['seed']!=19+row['repeat'] or 'width' in profile or 'training' in profile or design['A']['arrival']!=row['arrival']:
            errors.append('A_REFERENCE_ROLE_PROFILE_MISMATCH:'+row['root'])
        if approval['inputs_sha256']['A/numerical-profile.json']!=digest(profile_path.read_bytes()):errors.append('A_REFERENCE_PROFILE_CHANGED:'+row['root'])
        records.append(dict(root=row['root'],repeat=row['repeat'],arrival=row['arrival'],seed=profile['seed'],audit_file=approval_path.name,
            audit_sha256=row['audit_sha256'],numerical_profile_sha256=digest(profile_path.read_bytes())))
    return dict(schema='e5-native-A-worker-equivalence-gate-v2',status='PASS' if not errors else 'FAIL',errors=errors,role='A',
        candidate_worker_sha256=NEW_SHA,reference_worker_sha256=OLD_SHA,source_proof=proof,approved_references=records,
        per_case_requirements=['Actual candidate A numerical-profile must equal the selected same-seed/same-arrival Native A profile.',
            'All selected Native approval inputs must rehash; candidate all768 raw logits/tokens and timing arithmetic must pass exact comparison.',
            'Bind this gate raw SHA in candidate profile/input-freeze; recheck exact worker pair and sole byte/AST change.'],
        disallowed=['No reuse of old width4096 or width2048 B/C numeric references for width1024.',
            'No reuse of old Native timing or memory observations as a new-width complete-cohort performance/feasibility result.',
            'No general equivalence authorization for future worker edits.'],
        checker_sha256=digest(Path(__file__).read_bytes()),raw_logits_rehashed_in_this_static_gate=False,
        numerical_reference_reuse_only=True,formal_E5_eligible=False)


if __name__=='__main__':
    gate=build_gate();path=HERE/'native-A-worker-equivalence-gate-v2.json';path.write_text(json.dumps(gate,indent=2)+'\n')
    print(json.dumps({k:gate[k] for k in ('status','errors','candidate_worker_sha256','reference_worker_sha256')}));raise SystemExit(0 if gate['status']=='PASS' else 1)
