"""Small offline boundary checks; no GPU, workload or full raw replay."""
import copy, importlib.util, json, tempfile, unittest
from pathlib import Path
HERE=Path(__file__).resolve().parent
spec=importlib.util.spec_from_file_location('raw_v4',HERE/'e5_preformal_raw_audit_v4.py')
m=importlib.util.module_from_spec(spec);spec.loader.exec_module(m)

def pair():
    handle=dict(idx=1,generation=1,bytes=4,allocation_pointer=100,base=100)
    left=dict(status='PASS_RAW_RESIDENT_BOUND',details=dict(common_window_ns=[1,10],maximum_counterfactual_ABC_bytes=12,
        maximum_tied_intervals=[[2,8]],candidate_intervals=[dict(interval_ns=[2,8],eligible=True,counterfactual_ABC_bytes=12,
        B_exact_sealed_bytes=4,selected_generations={r:[copy.deepcopy(handle)] for r in ('A','C')})]))
    row=dict(interval_id=1,interval_ns=[2,8],counterfactual_keep_B_resident_ABC_lower_bytes=12,B_exact_sealed_bytes=4,
        role_proofs={r:dict(handles=[copy.deepcopy(handle)]) for r in ('A','C')})
    right=dict(details=dict(full_resident_counterfactual_ABC=dict(qualified=True,base_interval_ns=[1,10],
        counterfactual_keep_B_resident_ABC_lower_bytes=12,eligible_intervals=[row],rejected_intervals=[],maximum_tie_interval_ids=[1])))
    return left,right

class RawGateBoundary(unittest.TestCase):
    def test_exact_dependency_bytes(self):
        for name,digest in m.DEPS.items():self.assertEqual(m.sha(HERE/name),digest)
        self.assertEqual(m.sha(HERE/'e5-final6-audit-amendment-v1.json'),m.AMENDMENT_SHA)
    def test_original_denominator_and_profiles(self):
        self.assertEqual(len(m.IDS),6)
        for a,digest in m.PROFILES.items():self.assertEqual(m.sha(HERE/f'e5-candidate-profile-{a}-v1.json'),digest)
        self.assertEqual(m.sha(HERE/'e5-final6-pilot-batch02-plan-v1.json'),m.PILOT_PLAN_SHA)
    def test_equivalent_common_window(self):m.crosscheck_intervals(*pair())
    def test_disjoint_window_rejected(self):
        a,b=pair();a['details']['common_window_ns']=[2,10]
        with self.assertRaises(ValueError):m.crosscheck_intervals(a,b)
    def test_dropped_interval_rejected(self):
        a,b=pair();b['details']['full_resident_counterfactual_ABC']['rejected_intervals']=[dict(interval_ns=[9,10])]
        with self.assertRaises(ValueError):m.crosscheck_intervals(a,b)
    def test_changed_pointer_rejected(self):
        a,b=pair();b['details']['full_resident_counterfactual_ABC']['eligible_intervals'][0]['role_proofs']['A']['handles'][0]['allocation_pointer']=101
        with self.assertRaises(ValueError):m.crosscheck_intervals(a,b)
    def test_changed_generation_rejected(self):
        a,b=pair();b['details']['full_resident_counterfactual_ABC']['eligible_intervals'][0]['role_proofs']['C']['handles'][0]['generation']=2
        with self.assertRaises(ValueError):m.crosscheck_intervals(a,b)
    def test_missing_maximum_tie_rejected(self):
        a,b=pair();a['details']['maximum_tied_intervals']=[]
        with self.assertRaises(ValueError):m.crosscheck_intervals(a,b)
    def test_bound_changed_input_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            p=Path(tmp)/'input';p.write_text('a');r=m.RawInputs();r.bind(p);p.write_text('b')
            with self.assertRaises(ValueError):r.bind(p)
    def test_report_escape_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaises(ValueError):m.RawInputs().report_inputs(Path(tmp),dict(inputs_sha256={'../outside':'a'*64}))
    def test_missing_six_never_passes(self):
        with tempfile.TemporaryDirectory() as tmp:
            p=Path(tmp)/'spec.json';p.write_text('{}');out=Path(tmp)/'new'
            report=m.audit(p,out)
            self.assertEqual(report['status'],'FAIL');self.assertFalse(report['formal_budget_eligible'])
            self.assertEqual(report['verified_pilots'],0)
            self.assertEqual(json.loads((out/'raw-inputs-manifest.json').read_text())['status'],'PARTIAL_FAILED_REPLAY')
            with self.assertRaises(ValueError):m.audit(p,out)
    def test_failed_original_report_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            p=Path(tmp)/'report.json';p.write_text(json.dumps(dict(schema='test',status='FAIL',checker_sha256='a'*64,errors=[],missing=[],inputs_sha256={})))
            with self.assertRaises(ValueError):m.RawInputs().report(tmp,dict(file=p.name,sha256=m.sha(p)),'test','a'*64)

if __name__=='__main__':unittest.main()
