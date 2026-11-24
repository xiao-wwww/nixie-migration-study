"""CPU-only admission and extracted dispatch fixtures; no app/core imports."""
import ast
import copy
import hashlib
import json
from pathlib import Path
import tempfile
import threading
from types import SimpleNamespace
import unittest
import e5_formal_admission_v1 as formal
import e5_restore_schedule_v1 as restore
from test_e5_restore_schedule_v1 import sample as resource_fixture

HERE=Path(__file__).resolve().parent
TREE=ast.parse((HERE/'e5_cohort_case_v5.py').read_text())
MAIN=next(n for n in TREE.body if isinstance(n,ast.FunctionDef) and n.name=='main')
NESTED={n.name:n for n in MAIN.body if isinstance(n,ast.FunctionDef)}
def sha(path):return hashlib.sha256(Path(path).read_bytes()).hexdigest()
def save(path,value):Path(path).write_text(json.dumps(value))
def extract(name,namespace):
    tree=ast.Module(body=[copy.deepcopy(NESTED[name])],type_ignores=[])
    exec(compile(ast.fix_missing_locations(tree),'<extracted-controller>', 'exec'),namespace)
    return namespace[name]
def operation_factory(namespace):
    factory=ast.parse('def factory():\n sequence=5\n return operation\n').body[0]
    factory.body.insert(1,copy.deepcopy(NESTED['operation']))
    exec(compile(ast.fix_missing_locations(ast.Module(body=[factory],type_ignores=[])),'<extracted-operation>','exec'),namespace)
    return namespace['factory']()


class DispatcherFixtures(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup);root=Path(self.tmp.name)
        (root/'operations').mkdir();(root/'arrivals').mkdir();manifest=root/'config.json';manifest.write_text('{}')
        now=10_000_000_200;row=resource_fixture();row['ownership_scope']='strict_live_and_registry'
        canonical=hashlib.sha256(json.dumps(row,sort_keys=True,separators=(',',':'),ensure_ascii=False,allow_nan=False).encode()).hexdigest()
        publication=dict(sample_number=row['number'],sample_canonical_sha256=canonical,published_ns=10_000_000_101)
        chosen=dict(request_id=1,scheduled_ns=10_000_000_150,selection_ns=10_000_000_110)
        schedule=dict(selection=chosen,eligible_observed_ns=10_000_000_105,marker=None,marker_observed_ns=None,forced_scene_not_covered=False)
        save(root/'arrivals/0001.json',dict(session_id='s',request_id=1,scheduled_ns=chosen['scheduled_ns'],emitted_ns=10_000_000_160))
        self.calls=[]
        def run(argv,**kwargs):
            self.calls.append(argv)
            response=dict(status='PASS',session_id='s',operation_id='s-6',sequence=6,action='restore_b',strategy='global',state='ab_resumed',b_held=False)
            return SimpleNamespace(returncode=0,stdout=json.dumps(response).encode(),stderr=b'')
        def popen(argv,**kwargs):
            value=run(argv,**kwargs)
            return SimpleNamespace(pid=12345,returncode=value.returncode,communicate=lambda **kw:(value.stdout,value.stderr),kill=lambda:None)
        self.ns=dict(root=root,repo=root,manifest_path=manifest,config_sha=sha(manifest),sha=sha,save=save,load=lambda p:json.loads(Path(p).read_text()),
            time=SimpleNamespace(monotonic_ns=lambda:now),subprocess=SimpleNamespace(run=run,Popen=popen,PIPE=-1,TimeoutExpired=TimeoutError),
            h=SimpleNamespace(NIXIE='/fake/nixie',ENV={}),session='s',json=json,threading=threading,
            controller_failed=threading.Event(),stop_restore=threading.Event(),publisher_errors=[],live_children=lambda:None,
            sample=lambda *a,**k:copy.deepcopy(row),sample_lock=threading.Lock(),launch_lock=threading.Lock(),latest_sample=row,latest_publication=publication,
            monitor_session='session',GPU_UUID='GPU-known',restore=restore,
            restore_policy={'same':True},RESTORE_POLICY={'same':True},args=SimpleNamespace(strategy='global'),
            prepare_restore_record=lambda:schedule,background=lambda fn,*a,**kw:fn())
        extract('raw_command',self.ns);self.operation=operation_factory(self.ns);self.schedule=schedule
    def test_selected_original_marker_dispatches_once_with_actual_begin(self):
        result=self.operation('restore_b',restore_bytes=76*restore.MIB)
        self.assertEqual(result['status'],'PASS');self.assertEqual(len(self.calls),1)
        report=json.loads((self.ns['root']/'restore-schedule.json').read_text())
        command=json.loads((self.ns['root']/'operations/006-restore_b/command.json').read_text())
        self.assertEqual(report['dispatch_ns'],command['start_ns']);self.assertEqual(report['dispatch_count'],1)
        self.assertEqual(report['dispatch_sample']['sample_publication'],self.ns['latest_publication'])
    def test_stale_latest_sample_refuses_without_retry(self):
        self.ns['time'].monotonic_ns=lambda:20_000_000_000
        with self.assertRaises(RuntimeError):self.operation('restore_b',restore_bytes=76*restore.MIB)
        self.assertEqual(self.calls,[])
    def test_failure_flag_supersedes_prior_pass(self):
        self.ns['controller_failed'].set()
        with self.assertRaises(RuntimeError):self.operation('restore_b',restore_bytes=76*restore.MIB)
        self.assertEqual(self.calls,[])
    def test_wrong_original_marker_refuses(self):
        p=self.ns['root']/'arrivals/0001.json';row=json.loads(p.read_text());row['request_id']=2;save(p,row)
        with self.assertRaises(RuntimeError):self.operation('restore_b',restore_bytes=76*restore.MIB)
        self.assertEqual(self.calls,[])
    def test_publication_cannot_substitute_another_sample(self):
        self.ns['latest_publication']['sample_number']=6
        with self.assertRaises(RuntimeError):self.operation('restore_b',restore_bytes=76*restore.MIB)
        self.assertEqual(self.calls,[])
    def test_no_future_completes_work_but_preserves_forced_missing_scene(self):
        self.schedule['selection'].update(request_id=None,scheduled_ns=None);self.schedule['forced_scene_not_covered']=True
        self.operation('restore_b',restore_bytes=76*restore.MIB)
        report=json.loads((self.ns['root']/'restore-schedule.json').read_text())
        self.assertTrue(report['forced_scene_not_covered']);self.assertEqual(len(self.calls),1);self.assertIsNone(report['marker'])
    def test_actual_launch_cannot_outlive_validation_deadline(self):
        permit=dict(valid_through_monotonic_ns=10_000_000_199)
        with self.assertRaises(RuntimeError):self.ns['raw_command'](self.ns['root']/'deadline',['fake'],launch_guard=lambda:permit)
        self.assertEqual(self.calls,[])
    def test_cleanup_cancellation_prevents_late_dispatch(self):
        self.ns['stop_restore'].set()
        with self.assertRaises(RuntimeError):self.operation('restore_b',restore_bytes=76*restore.MIB)
        self.assertEqual(self.calls,[])


class FormalReceiptFixtures(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup);self.path=Path(self.tmp.name)/'receipt.json'
        self.profiles={k:json.loads((HERE/f'e5-candidate-profile-{k}-v1.json').read_text()) for k in ('steady','burst')}
        checker='c'*64;ps=dict(steady='a'*64,burst='b'*64);identity={'fixed':'fixture'}
        pilots=[]
        for a in ('steady','burst'):
            for s in ('wait','global','local'):
                item=dict(case_id=f'e5-pilot-r1-{a}-{s}',repeat=1,arrival=a,strategy=s,root=f'/fixture/{a}/{s}',profile_sha256=ps[a])
                item.update({k:'d'*64 for k in ('input_freeze_sha256','whole_report_sha256','protocol_report_sha256','startup_report_sha256','restore_report_sha256','budget_report_sha256')});pilots.append(item)
        budget=dict(status='PASS_ARITHMETIC_FROM_BOUND_RAW_ROWS',expected_pilots=6,verified_pilots=6,cap_reselected_after_pilots=False,
            maximum_six_case_role_reservation_bytes=dict(A=92*restore.MIB,B=76*restore.MIB,C=76*restore.MIB),maximum_six_case_pair_upper_bytes=168*restore.MIB,
            selected_managed_cap_bytes=192*restore.MIB,selected_role_quota_bytes=dict(A=104*restore.MIB,B=88*restore.MIB,C=88*restore.MIB),selected_SHM_bytes=384*restore.MIB,
            minimum_four_case_counterfactual_ABC_lower_bytes=244*restore.MIB,
            rule=dict(pair_margin_bytes=24*restore.MIB,role_margin_bytes=12*restore.MIB,quota_rounding_bytes=2*restore.MIB,cap_rounding_bytes=8*restore.MIB),
            migration_cases=[dict(arrival=a,strategy=s,maximum_counterfactual_ABC_bytes=244*restore.MIB,B_exact_sealed_bytes=76*restore.MIB,positive_deficit_lower_bytes=52*restore.MIB,qualified_intervals=1) for a in ('steady','burst') for s in ('global','local')])
        self.receipt=dict(schema='e5-preformal-raw-validation-v1',status='PASS',formal_budget_eligible=True,expected_pilots=6,verified_pilots=6,errors=[],missing=[],
            checker_sha256=checker,identity=identity,profile_sha256=ps,pilot_bindings=pilots,selection_sha256='e'*64,
            budget_summary=budget,raw_inputs_manifest=dict(path='/fixture/raw-list.json',sha256='f'*64,count=100))
        self.gate=dict(identity=identity,profiles={k:dict(sha256=v) for k,v in ps.items()},pilot_bindings=pilots,selection_sha256='e'*64,budget_summary=budget,
            raw_validation_receipt=dict(path=str(self.path),sha256='0'*64,checker_sha256=checker))
        approvals=[dict(case_id=x['case_id'],root=x['root'],path=x['root']+'/whole.json',sha256=x['whole_report_sha256'],checker_sha256='9'*64) for x in pilots]
        self.gate.update(correctness_pilots=copy.deepcopy(approvals),scene_pilots=copy.deepcopy(approvals))
        self.manifest=dict(external_bindings=dict(raw_validation_checker_sha256=checker,components=dict(whole_case_checker=dict(sha256='9'*64))));self.freeze=dict(formal_raw_adapter_sha256=checker)
    def check(self):
        save(self.path,self.receipt);self.gate['raw_validation_receipt']['sha256']=sha(self.path)
        return formal.verify_prior_raw_validation(self.manifest,self.gate,self.freeze,self.profiles)
    def test_exact_bound_small_receipt(self):self.assertEqual(self.check()['status'],'PASS')
    def test_missing_raw_adapter_binding(self):
        self.freeze['formal_raw_adapter_sha256']='0'*64
        with self.assertRaises(ValueError):self.check()
    def test_missing_original_pilot_refuses(self):
        self.receipt['pilot_bindings'].pop()
        with self.assertRaises(ValueError):self.check()
    def test_margin_cannot_be_lowered_to_fit(self):
        self.receipt['budget_summary']['rule']['pair_margin_bytes']=23*restore.MIB
        with self.assertRaises(ValueError):self.check()
    def test_lower_final_peak_does_not_reselect_original_candidate(self):
        self.receipt['budget_summary']['maximum_six_case_role_reservation_bytes']['A']=90*restore.MIB
        self.receipt['budget_summary']['maximum_six_case_pair_upper_bytes']=166*restore.MIB
        self.assertEqual(self.check()['status'],'PASS')
    def test_higher_final_peak_consuming_margin_fails(self):
        self.receipt['budget_summary']['maximum_six_case_role_reservation_bytes']['A']=94*restore.MIB
        with self.assertRaises(ValueError):self.check()
    def test_one_migration_missing_positive_deficit_fails(self):
        self.receipt['budget_summary']['migration_cases'][0]['maximum_counterfactual_ABC_bytes']=192*restore.MIB
        with self.assertRaises(ValueError):self.check()
    def test_raw_receipt_manifest_cycle_refused(self):
        self.receipt['formal_manifest_sha256']='0'*64
        with self.assertRaises(ValueError):self.check()
    def test_exclusive_attempt_record_never_overwritten(self):
        p=Path(self.tmp.name)/'claim.json';formal.exclusive_json(p,{'case':'once'})
        before=p.read_bytes()
        with self.assertRaises(FileExistsError):formal.exclusive_json(p,{'case':'replacement'})
        self.assertEqual(before,p.read_bytes())


if __name__=='__main__':unittest.main()
