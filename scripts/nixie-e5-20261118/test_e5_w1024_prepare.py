"""CPU-only narrow revision and /proc receipt checks; no controller import."""
import ast
import copy
import hashlib
import json
from pathlib import Path
import tempfile
import time
import unittest

BASE=Path(__file__).resolve().parent
def tree(name):return ast.parse((BASE/name).read_text())
def function(module,name):return next(node for node in ast.walk(module) if isinstance(node,ast.FunctionDef) and node.name==name)
V3=tree('e5_cohort_case_v4b.py');V4=tree('e5_cohort_case_v4c.py')
WORKER_SHA=hashlib.sha256((BASE/'e5_app_worker_v3.py').read_bytes()).hexdigest()
space={'Path':Path,'time':time,'hashlib':hashlib,'WORKER_SHA':WORKER_SHA}
exec(compile(ast.Module(body=[function(V4,name) for name in ('proc_memory_diagnostics','native_approval_path','validate_native_identity')],type_ignores=[]),'<pure predicates>','exec'),space)
diagnose=space['proc_memory_diagnostics']
IDENTITY=dict(pid=10,starttime_ticks=20,pgid=10)


class NormalizeAllowedChanges(ast.NodeTransformer):
    def visit_Constant(self,node):
        mapping={'e5_app_worker_v3.py':'e5_app_worker_v2.py',
                 'e5_role_audit_v3.py':'e5_role_audit_v2.py','e5_native_audit_v3.py':'e5_native_audit_v2.py'}
        if isinstance(node.value,str) and node.value in mapping:node.value=mapping[node.value]
        return node
    def visit_Tuple(self,node):
        if all(isinstance(x,ast.Constant) for x in node.elts) and [x.value for x in node.elts]==[1024,2048,4096,6144,8192]:node.elts=node.elts[1:]
        return self.generic_visit(node)
    def visit_Call(self,node):
        # The only added design fields are descriptions/mappings, not controls.
        node.keywords=[x for x in node.keywords if x.arg not in ('linux_memory_diagnostics','script_files')]
        return self.generic_visit(node)
    def visit_Assign(self,node):
        if len(node.targets)==1 and isinstance(node.targets[0],ast.Subscript) and isinstance(node.targets[0].slice,ast.Constant) and node.targets[0].slice.value=='linux_memory_diagnostics':return None
        return self.generic_visit(node)


class PreparationTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory();self.proc=Path(self.temp.name)
        (self.proc/'meminfo').write_text('MemAvailable: 2048 kB\nCached: 100 kB\nShmem: 32 kB\n')
        (self.proc/'10').mkdir();(self.proc/'10'/'status').write_text('Name:\ttest\nPid:\t10\nVmRSS:\t123 kB\nRssAnon:\t100 kB\nRssFile:\t23 kB\n')
    def tearDown(self):self.temp.cleanup()
    def run_diagnostics(self,reader):return diagnose({'A':IDENTITY},{},self.proc,reader)
    def test_raw_and_unit_conversion(self):
        value=self.run_diagnostics(lambda pid:dict(IDENTITY));row=value['processes']['role:A']
        self.assertEqual(row['rss_bytes'],123*1024);self.assertIsNone(row['rss_shmem_bytes'])
        self.assertEqual(value['system']['bytes']['MemAvailable'],2048*1024)
        self.assertIn('VmRSS',row['raw']);self.assertTrue(value['diagnostic_only'])
    def test_exited_owned_pid_is_unavailable_not_zero(self):
        def gone(pid):raise FileNotFoundError('process exited')
        row=self.run_diagnostics(gone)['processes']['role:A']
        self.assertEqual(row['status'],'UNAVAILABLE_OR_IDENTITY_CHANGED');self.assertNotIn('rss_bytes',row)
    def test_reused_pid_is_not_attributed(self):
        row=self.run_diagnostics(lambda pid:{**IDENTITY,'starttime_ticks':99})['processes']['role:A']
        self.assertNotIn('raw',row);self.assertNotIn('rss_bytes',row)
    def test_identity_race_is_not_attributed(self):
        calls=[]
        def identity(pid):calls.append(pid);return dict(IDENTITY) if len(calls)==1 else {**IDENTITY,'starttime_ticks':99}
        row=self.run_diagnostics(identity)['processes']['role:A']
        self.assertEqual(len(calls),2);self.assertNotIn('rss_bytes',row)
    def test_absent_meminfo_does_not_replace_guard(self):
        (self.proc/'meminfo').unlink()
        result=self.run_diagnostics(lambda pid:dict(IDENTITY))
        self.assertEqual(result['system']['status'],'UNAVAILABLE')
        self.assertEqual(result['processes']['role:A']['status'],'OBSERVED_STABLE_IDENTITY')
    def test_frozen_worker_diff_is_exactly_one_width(self):
        old=(BASE/'e5_app_worker_v2.py').read_bytes();new=(BASE/'e5_app_worker_v3.py').read_bytes()
        self.assertEqual(new,old.replace(b'width not in (2048,4096,6144,8192)',b'width not in (1024,2048,4096,6144,8192)'))
    def test_controller_guard_and_cleanup_semantics_unchanged(self):
        # Input admission intentionally gains explicit A equivalence. Everything
        # in the live control/guard/cleanup path must remain structurally equal.
        for old in ast.walk(V3):
            if isinstance(old,ast.FunctionDef) and old.name not in ('main','assert_inputs','native_approval_path','validate_native_identity'):
                new=function(V4,old.name)
                self.assertEqual(ast.dump(NormalizeAllowedChanges().visit(copy.deepcopy(old))),
                                 ast.dump(NormalizeAllowedChanges().visit(copy.deepcopy(new))),old.name)
        old_try=[n for n in function(V3,'main').body if isinstance(n,ast.Try)]
        new_try=[n for n in function(V4,'main').body if isinstance(n,ast.Try)]
        self.assertEqual([ast.dump(n) for n in old_try],[ast.dump(n) for n in new_try])
    def test_native_only_width_worker_and_explicit_names_changed(self):
        old=NormalizeAllowedChanges().visit(function(tree('e5_native_case_v2.py'),'main'))
        new=NormalizeAllowedChanges().visit(function(tree('e5_native_case_v3.py'),'main'))
        self.assertEqual(ast.dump(old),ast.dump(new))
    def reference_fixture(self):
        refroot=BASE/'e5-native-a-w4096-r1-steady-01'
        gate=json.loads((BASE/'native-A-worker-equivalence-gate-v2.json').read_text())
        ref=next(x for x in gate['approved_references'] if x['root']==refroot.name)
        ref={**ref,'root':str(refroot)}
        design=json.loads((refroot/'design.json').read_text())
        training={k:v for k,v in design['training'].items() if k!='counting'};training['width']=1024
        return ['A',ref,design,training,dict(A=20,B=20,C=120),1,'steady',gate,
                ref['numerical_profile_sha256'],(BASE/'e5_app_worker.py').read_bytes(),(BASE/'e5_app_worker_v3.py').read_bytes()]
    def test_exact_old_A_equivalence_is_accepted(self):space['validate_native_identity'](*self.reference_fixture())
    def test_old_A_cannot_be_used_for_burst_without_matching_reference(self):
        args=self.reference_fixture();args[6]='burst'
        with self.assertRaises(ValueError):space['validate_native_identity'](*args)
    def test_old_B_cannot_use_A_equivalence(self):
        args=self.reference_fixture();args[0]='B'
        with self.assertRaises(ValueError):space['validate_native_identity'](*args)
    def test_changed_worker_bytes_do_not_inherit_equivalence(self):
        args=self.reference_fixture();args[-1]+=b'\n'
        with self.assertRaises(ValueError):space['validate_native_identity'](*args)
    def test_missing_or_mismatched_A_approval_is_rejected(self):
        args=self.reference_fixture();args[7]=None
        with self.assertRaises(ValueError):space['validate_native_identity'](*args)
        args=self.reference_fixture();args[8]='0'*64
        with self.assertRaises(ValueError):space['validate_native_identity'](*args)
    def test_native_approval_basename_cannot_escape_root(self):
        for name in ('../approval.json','/absolute.json','sub/independent-native-audit-v2.json'):
            with self.assertRaises(ValueError):space['native_approval_path'](dict(root='root',audit_file=name))


if __name__=='__main__':unittest.main()
