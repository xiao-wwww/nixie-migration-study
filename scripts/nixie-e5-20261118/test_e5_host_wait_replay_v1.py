"""Replay only small host-wait records; never starts a workload or GPU query."""
import copy,importlib.util,json,unittest
from pathlib import Path
HERE=Path(__file__).resolve().parent
s=importlib.util.spec_from_file_location('wait_replay',HERE/'e5_preformal_raw_audit_v5.py')
m=importlib.util.module_from_spec(s);s.loader.exec_module(m)
POLICY=json.loads((HERE/'e5-final6-pilot-batch03-plan-v1.json').read_text())['external_host_admission_policy']
CASE='e5-cohort-pilot-r1-steady-wait-03'
def rows(attempt):return [json.loads(s) for s in (HERE/(CASE+'-host-wait-'+attempt+'.jsonl')).read_text().splitlines() if s]
class HostWaitReplay(unittest.TestCase):
    def test_actual_timeout_is_unexecuted(self):
        a=rows('01');r=m.audit_host_wait_rows(a,a[0]['launch_sha256'],POLICY)
        self.assertEqual(r['classification'],'UNEXECUTED_HOST_NOT_READY')
    def test_actual_later_ready_is_separate_wait(self):
        a=rows('02');r=m.audit_host_wait_rows(a,a[0]['launch_sha256'],POLICY)
        self.assertEqual(r['classification'],'HOST_READY_CALLING_ORIGINAL_RUNNER');self.assertGreaterEqual(r['observed_stable_seconds'],30)
    def test_changed_launch_rejected(self):
        a=rows('02')
        with self.assertRaises(ValueError):m.audit_host_wait_rows(a,'0'*64,POLICY)
    def test_changed_threshold_rejected(self):
        a=rows('02');a[0]['minimum_bytes']-=1
        with self.assertRaises(ValueError):m.audit_host_wait_rows(a,a[0]['launch_sha256'],POLICY)
    def test_nonreset_stable_window_rejected(self):
        a=rows('02');a[2]['available_bytes']=0
        with self.assertRaises(ValueError):m.audit_host_wait_rows(a,a[0]['launch_sha256'],POLICY)
    def test_forged_elapsed_rejected(self):
        a=rows('02');a[-2]['stable_seconds']+=30
        with self.assertRaises(ValueError):m.audit_host_wait_rows(a,a[0]['launch_sha256'],POLICY)
    def test_timeout_cannot_be_launch(self):
        a=rows('01');a[-1]['status']='HOST_READY_CALLING_ORIGINAL_RUNNER'
        with self.assertRaises(ValueError):m.audit_host_wait_rows(a,a[0]['launch_sha256'],POLICY)
    def test_reordered_samples_rejected(self):
        a=rows('02');a[0],a[1]=a[1],a[0]
        with self.assertRaises(ValueError):m.audit_host_wait_rows(a,a[0]['launch_sha256'],POLICY)
if __name__=='__main__':unittest.main()
