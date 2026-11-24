"""New-width Native raw comparisons and narrow old-A equivalence boundaries."""
import json
from pathlib import Path
import tempfile
import e5_role_audit_v2 as audit
import test_e5_role_audit as helper

BASE=Path(__file__).resolve().parent
REFS={'A':BASE/'e5-native-a-w4096-r1-steady-01','B':BASE/'e5-native-b-w2048-r1-01','C':BASE/'e5-native-c-w2048-r1-01'}


def reference_hash(role):return audit.sha_file(REFS[role]/('independent-native-audit-v1.json' if role=='A' else 'independent-native-audit-v2.json'))
def check(root,role,approval=None,filename=None):
    return audit.audit_role_numerics(root,role,REFS[role],expected_reference_audit_sha256=approval or reference_hash(role),
        reference_audit_filename=filename or ('independent-native-audit-v1.json' if role=='A' else 'independent-native-audit-v2.json'))


def main():
    results=[]
    def record(name,value,expected_pass,code=None):
        ok=(value['status']=='PASS')==expected_pass and (code is None or any(code in e for e in value['errors']))
        results.append(dict(name=name,status='PASS' if ok else 'FAIL',observed=value['status'],errors=value['errors']))
    record('new_width_B_Native_self',check(REFS['B'],'B'),True)
    record('new_width_C_Native_self',check(REFS['C'],'C'),True)
    record('wrong_reference_approval_rejected',check(REFS['B'],'B',approval='0'*64),False,'REFERENCE_APPROVAL_HASH_CHANGED')
    record('unsafe_reference_filename_rejected',check(REFS['B'],'B',filename='../independent-native-audit-v2.json'),False,'EXPLICIT_SAFE_REFERENCE_AUDIT_FILENAME_REQUIRED')
    fixture_parent=BASE/'cpu-role-fixtures';fixture_parent.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(dir=fixture_parent) as temporary:
        root=Path(temporary);helper.link_tree(REFS['A'],root)
        design=helper.load(root/'design.json');design['training']['width']=2048;design['script_sha256']['worker']=audit.NEW_WORKER_SHA
        gate_path=BASE/'native-A-worker-equivalence-gate-v1.json'
        design['native_A_equivalence']=dict(file='native-A-equivalence-gate.json',sha256=audit.sha_file(gate_path))
        helper.replace(root/'design.json',design);helper.replace(root/'native-A-equivalence-gate.json',gate_path.read_bytes())
        helper.replace(root/'scripts-snapshot/e5_app_worker_v2.py',(BASE/'e5_app_worker_v2.py').read_bytes())
        record('old_A_exact_numeric_truth_with_byte_equivalence',check(root,'A'),True)
        helper.replace(root/'scripts-snapshot/e5_app_worker_v2.py',(BASE/'e5_app_worker_v2.py').read_bytes()+b'\n# unauthorized edit\n')
        record('additional_worker_edit_rejected',check(root,'A'),False,'A_EXACT_SOLE_ADMISSION_LITERAL_CHANGE')
        helper.replace(root/'scripts-snapshot/e5_app_worker_v2.py',(BASE/'e5_app_worker_v2.py').read_bytes())
        root.joinpath('native-A-equivalence-gate.json').unlink()
        record('missing_A_equivalence_gate_rejected',check(root,'A'),False,'MISSING_OR_MALFORMED_ROLE_EVIDENCE')
    with tempfile.TemporaryDirectory(dir=fixture_parent) as temporary:
        root=Path(temporary);helper.link_tree(REFS['B'],root);helper.changed_checkpoint(root)
        record('new_width_checkpoint_tamper_rejected',check(root,'B'),False,'STATE_CHECKPOINT_DIFFERS_FROM_NATIVE')
    unchanged=[]
    for role,root in REFS.items():
        approval=helper.load(root/('independent-native-audit-v1.json' if role=='A' else 'independent-native-audit-v2.json'))
        unchanged.append(all(audit.sha_file(root/p)==expected for p,expected in approval['inputs_sha256'].items()))
    report=dict(schema='e5-role-audit-v2-cpu-readiness',status='PASS' if all(r['status']=='PASS' for r in results) and all(unchanged) else 'FAIL',
        tests=len(results),results=results,reference_inputs_unchanged=all(unchanged),checker_sha256=audit.sha_file(audit.__file__),
        native_checker_sha256=audit.NATIVE_CHECKER_SHA,scope='Isolated hardlink CPU fixtures only. Candidate metadata in A fixture is synthetic; no new Native execution or timing result is claimed.')
    (BASE/'e5-role-audit-cpu-readiness-v2.json').write_text(json.dumps(report,indent=2)+'\n')
    print(json.dumps(report));raise SystemExit(0 if report['status']=='PASS' else 1)


if __name__=='__main__':main()
