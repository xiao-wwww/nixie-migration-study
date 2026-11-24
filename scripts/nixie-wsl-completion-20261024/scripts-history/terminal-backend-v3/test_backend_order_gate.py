import json,tempfile,unittest
from pathlib import Path
from backend_order_gate import run
from test_validate_backend_order import producer,consumer,e

class Gate(unittest.TestCase):
    def gate(self,events=None,text=None):
        with tempfile.TemporaryDirectory() as d:
            if events is not None or text is not None:
                Path(d,'daemon.trace.log').write_text(text if text is not None else '\n'.join(map(json.dumps,events)))
            return run(d)
    def test_missing_trace(self):self.assertFalse(self.gate()['gate_pass'])
    def test_empty_present_trace(self):self.assertTrue(self.gate([])['gate_pass'])
    def test_unrelated_events(self):self.assertEqual(self.gate([{'event_type':'hybrid_active_set'}])['status'],'NOT_APPLICABLE_NO_MIGRATION')
    def test_malformed(self):self.assertFalse(self.gate(text='NIXIE_EVENT {bad')['gate_pass'])
    def test_reservation_only(self):self.assertFalse(self.gate([e('shm_reserve',1)])['gate_pass'])
    def test_cancel_only(self):self.assertFalse(self.gate([e('migration_cancelled',3,success=False,bytes=0)])['gate_pass'])
    def test_valid_copy(self):self.assertTrue(self.gate(producer()+consumer())['gate_pass'])
    def test_invalid_copy(self):self.assertFalse(self.gate(producer()+consumer(4,10))['gate_pass'])

if __name__=='__main__':unittest.main()
