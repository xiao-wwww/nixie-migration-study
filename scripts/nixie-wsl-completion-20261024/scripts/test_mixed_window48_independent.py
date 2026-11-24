"""Independent CPU-only arrival/active-window boundary checks; no case is run."""
import json,tempfile,unittest
from pathlib import Path
import run_mixed_window48 as w

class Design(unittest.TestCase):
    def test_fixed_horizons_and_prompt_denominator(self):
        for pattern,interval,last in [('uniform',1000,47_000_000_000),('burst',4000,44_000_000_000)]:
            rows=w.arrival_design(48,pattern,interval)
            self.assertEqual(len(rows),48);self.assertEqual(rows[-1]['offset_ns'],last)
            self.assertEqual([r['request_id'] for r in rows],list(range(48)))
            self.assertEqual([r['prompt_id'] for r in rows],[i%4 for i in range(48)])
    def test_pilot_reference_precedes_hybrid_and_formal_budget_is_separate(self):
        self.assertEqual([r['policy'] for r in w.planned_order('mixed-window-pilot')],['native-llm-solo','hybrid'])
        for phase,policies in [('mixed-native',{'native-llm-solo','native-admission'}),('mixed-nixie',{'temporal','hybrid'})]:
            rows=w.planned_order(phase);self.assertEqual(len(rows),12);self.assertEqual(rows,w.planned_order(phase))
            self.assertEqual({(r['policy'],r['arrival'],r['repeat']) for r in rows},{(p,a,r) for p in policies for a in ['uniform','burst'] for r in range(3)})
            self.assertTrue(all(r['requests']==48 and r['width']==10240 and r['seed']==20 for r in rows))

class ActiveWindow(unittest.TestCase):
    def audit(self,service,done,left=20,right=40,source='PASS',states=2,validation_status='PASS',state_status='PASS',inventory_status='PASS'):
        with tempfile.TemporaryDirectory() as td:
            folder=Path(td);(folder/'results.json').write_text(json.dumps(dict(status=source,workers={'train0':{'monotonic_ns':right},'train1':{'monotonic_ns':right+10}},llm={'requests':[dict(request_id=1,service_start_ns=service,done_ns=done)]})))
            validation=dict(status=validation_status,training={str(i):dict(status=state_status,state_inventory=dict(status=inventory_status,manifest_ns=left-i)) for i in range(states)})
            return w.active_window(folder,validation)
    def test_real_positive_service_intersection_passes(self):self.assertEqual(self.audit(15,25)['status'],'PASS')
    def test_boundary_touch_is_not_positive_intersection(self):
        self.assertEqual(self.audit(10,20)['status'],'INCONCLUSIVE');self.assertEqual(self.audit(40,50)['status'],'INCONCLUSIVE')
    def test_foreground_presence_or_queue_without_service_is_insufficient(self):self.assertEqual(self.audit(45,50)['status'],'INCONCLUSIVE')
    def test_nonoverlapping_training_states_cannot_pass(self):self.assertEqual(self.audit(1,100,left=50,right=40)['status'],'INCONCLUSIVE')
    def test_failed_source_and_missing_second_state_remain_inconclusive(self):
        self.assertEqual(self.audit(21,30,source='FAIL')['status'],'INCONCLUSIVE');self.assertEqual(self.audit(21,30,states=1)['status'],'INCONCLUSIVE')
    def test_upstream_validation_must_pass_before_window_can_pass(self):
        for status in ['FAIL','INCONCLUSIVE']:
            self.assertEqual(self.audit(21,30,validation_status=status)['status'],'INCONCLUSIVE')
    def test_training_and_inventory_must_both_pass_before_window_can_pass(self):
        self.assertEqual(self.audit(21,30,state_status='FAIL')['status'],'INCONCLUSIVE')
        self.assertEqual(self.audit(21,30,inventory_status='INCONCLUSIVE')['status'],'INCONCLUSIVE')

if __name__=='__main__':unittest.main()
