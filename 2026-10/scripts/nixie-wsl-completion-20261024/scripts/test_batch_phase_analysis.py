"""CPU-only negative and arithmetic tests; no GPU, daemon or monitor calls."""
import json,tempfile,unittest
from pathlib import Path
from unittest import mock
import batch_phase_analysis as b

def event(name,t,**kw):return dict(event=name,monotonic_ns=t,kind='train',pid=123,job='train0',**kw)
CRITICAL=dict(cycles=[dict(stop_ns=15,control_observed_end_ns=35,target_pids=[123])],intervals=[dict(stage='copy_gpu_shm',start_ns=25,end_ns=45,pid=123)])
TASK=[event('initialize',10),event('optimizer_step',20,step=1,samples=128,loss=1.),event('first_step_ready',21),event('first_step_released',30),event('optimizer_step',40,step=2,samples=256,loss=.5),event('complete',60,end_ns=45)]

class Phase(unittest.TestCase):
    def test_grouping_preserves_actual_nested_quantum_and_full_monitor_identity(self):
        a=b.grouping({'daemon':{'quantum_ms':250}},{},{'cohort':'fixture','timeout_seconds':3},'capacity')
        c=b.grouping({'daemon':{'quantum_ms':500}},{},{'cohort':'fixture','timeout_seconds':4},'capacity')
        self.assertEqual(a['quantum_ms'],250);self.assertEqual(c['quantum_ms'],500)
        self.assertNotEqual(a['monitor_identity_sha256'],c['monitor_identity_sha256'])
    def test_disjoint_phases_and_clipped_nonadditive_exposure(self):
        r=b.training_phases(TASK,CRITICAL);self.assertFalse(r['errors']);w=r['workers'][0]
        self.assertEqual([p['duration_ns'] for p in w['phases']],[20,15,15]);self.assertEqual(sum(p['duration_ns'] for p in w['phases']),w['observed_duration_ns'])
        self.assertEqual([p['targeted_stop_control_exposure_union_ns'] for p in w['phases']],[15,5,0])
        self.assertEqual([p['own_copy_envelope_exposure_union_ns'] for p in w['phases']],[5,15,0])
    def test_missing_release_is_invalid_not_steady_training(self):
        self.assertEqual(b.training_phases([e for e in TASK if e['event']!='first_step_released'],CRITICAL)['status'],'INVALID_INPUT')
    def test_failed_worker_is_censored_not_success_phase(self):
        r=b.training_phases(TASK[:-1],CRITICAL);self.assertEqual(r['workers'][0]['status'],'INCOMPLETE_CENSORED');self.assertNotIn('phases',r['workers'][0])
    def test_duplicate_complete_and_reversed_tail_rejected(self):
        for data in [TASK+[TASK[-1]],TASK[:-1]+[event('complete',42,end_ns=45)]]:self.assertEqual(b.training_phases(data,CRITICAL)['status'],'INVALID_INPUT')

class Receipt(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory();self.addCleanup(self.temp.cleanup);self.root=Path(self.temp.name);self.folder=self.root/'capacity-runs'/'run1';self.folder.mkdir(parents=True)
        self.summary=self.root/'cohort'/'summary.json';self.summary.parent.mkdir();self.ident={'cohort':'CPU_ONLY_FIXTURE','helper_sha256':'fixture'}
        self.put(self.folder/'metadata.json',dict(backend='native',width=1,steps=2,jobs=1,monitor_identity=self.ident));self.put(self.folder/'results.json',{'status':'PASS'})
        self.put(self.folder/'validation.json',{'status':'PASS'});self.put(self.summary.parent/'completion.json',{'status':'PASS','attempted':1,'planned':1})
        self.put(self.summary.parent/'design.json',{'phase':'native','order':[{}]})
        self.entry=dict(path=str(self.folder),status='PASS',validation_status='PASS',validation_filename='validation.json',validation_sha256=b.sha(self.folder/'validation.json'),monitor_identity=self.ident,policy='native-admission')
        self.put(self.summary,[self.entry]);(self.folder/'train0.log').write_text('\n'.join(json.dumps(e) for e in TASK)+'\n')
    def put(self,p,data):p.write_text(json.dumps(data))
    def test_exact_named_pass_is_eligible(self):self.assertTrue(b.receipt(self.summary,self.entry)['eligible'])
    def test_post_run_shutdown_failure_excludes_otherwise_pass_run(self):
        self.put(self.summary.parent/'completion.json',{'status':'FAIL'});self.assertFalse(b.receipt(self.summary,self.entry)['eligible'])
    def test_pilot_and_diagnostic_phase_never_enter_performance(self):
        for phase in ['pilot','mixed-window-pilot','mixed-priority-diagnostic','UNKNOWN']:
            self.put(self.summary.parent/'design.json',{'phase':phase,'order':[{}]});self.assertFalse(b.receipt(self.summary,self.entry)['eligible'])
    def test_explicit_no_performance_and_missing_phase_rejected(self):
        for design in [{'phase':'native','order':[{}],'allow_performance':False},{}]:
            self.put(self.summary.parent/'design.json',design);self.assertFalse(b.receipt(self.summary,self.entry)['eligible'])
    def test_partial_phase_cannot_be_promoted_by_pass_completion(self):
        self.put(self.summary.parent/'completion.json',{'status':'PASS','attempted':1,'planned':12});self.assertFalse(b.receipt(self.summary,self.entry)['eligible'])
    def test_hash_or_status_mismatch_cannot_select_better_report(self):
        self.put(self.folder/'newer-pass.json',{'status':'PASS'})
        for change in [{'validation_sha256':'wrong'},{'validation_status':'FAIL'},{'validation_filename':'../validation.json'}]:
            self.assertFalse(b.receipt(self.summary,dict(self.entry,**change))['eligible'])
    def test_nixie_unknown_backend_gate_is_ineligible(self):
        e=dict(self.entry,backend='nixie');self.assertIn('backend_gate_not_pass',b.receipt(self.summary,e)['errors'])
    def test_pipeline_preserves_input_and_excludes_failure(self):
        original={p:b.sha(p) for p in self.folder.iterdir()};out=self.root/'analysis'
        r=b.run([self.summary],out);self.assertTrue(r['runs'][0]['success_statistics_eligible']);self.assertEqual(r['groups'][0]['successful_runs'],1)
        self.assertEqual(original,{p:b.sha(p) for p in self.folder.iterdir()})
        self.put(self.summary.parent/'completion.json',{'status':'FAIL'})
        r=b.run([self.summary],self.root/'analysis-failed');self.assertEqual(r['groups'][0]['successful_runs'],0);self.assertEqual(r['groups'][0]['attempted_runs'],1)
    def test_safety_rejection_never_calls_parser(self):
        self.put(self.folder/'results.json',{'status':'NOT_RUN_SAFETY'});self.put(self.folder/'validation.json',{'status':'NOT_RUN_SAFETY'})
        e=dict(self.entry,status='NOT_RUN_SAFETY',validation_status='NOT_RUN_SAFETY',validation_sha256=b.sha(self.folder/'validation.json'));self.put(self.summary,[e])
        with mock.patch.object(b,'analyze_folder',side_effect=AssertionError('must not analyze unlaunched worker')):
            r=b.run([self.summary],self.root/'analysis');self.assertEqual(r['runs'][0]['disposition'],'SAFETY_REJECTION');self.assertEqual(r['groups'][0]['successful_runs'],0)
    def test_duplicate_and_inside_run_output_refused(self):
        with self.assertRaises(ValueError):b.run([self.summary,self.summary],self.root/'analysis')
        with self.assertRaises(ValueError):b.run([self.summary],self.folder/'derived')
    def test_failed_value_never_enters_run_mean(self):
        group={'kind':'capacity'}
        rows=[dict(group=group,run_id='pass',success_statistics_eligible=True,disposition='ELIGIBLE_SUCCESS',run_metrics={'metric':4.}),dict(group=group,run_id='fail',success_statistics_eligible=False,disposition='FAILED_OR_INELIGIBLE',run_metrics={'metric':4000.})]
        out=b.summarize(rows)[0];self.assertEqual(out['attempted_runs'],2);self.assertEqual(out['successful_runs'],1);self.assertEqual(out['metric_summary']['metric']['mean'],4.)

if __name__=='__main__':unittest.main()
