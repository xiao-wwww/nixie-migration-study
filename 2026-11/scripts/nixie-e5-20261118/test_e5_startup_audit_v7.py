"""Small CPU startup-order boundary tests; no imported controller or CUDA."""
import copy
import tempfile
import unittest
import e5_startup_audit_v7 as s


class StartupTests(unittest.TestCase):
    def fixture(self):
        identities={'42':dict(pid=42,starttime_ticks=1,pgid=42)};samples=[]
        def observed(number,stage,begin,end,stamp,floor,daemons):
            raw=dict(number=number,phase=stage,start_ns=begin,end_ns=end,status='PASS',windows=dict(minimum_bytes=floor,available_bytes=5*s.GIB),inventory=[])
            samples.append(raw)
            return dict(stage=stage,monotonic_ns=stamp,manifest_exists=False,manifest_sha256=None,daemon_identities=daemons,registry_observed=[],
                sample=dict(number=number,phase=stage,start_ns=begin,end_ns=end,windows_minimum_bytes=floor,windows_available_bytes=5*s.GIB))
        before=observed(1,'before_daemon',1,2,3,4*s.GIB,{})
        after=observed(2,'daemon_unopened',6,7,8,s.GIB,identities)
        ready=observed(3,'all_cpu_ready_unopened',12,13,14,s.GIB,identities)
        for e in (after,ready):e.update(state_expected_from_frozen_source='Unopened',state_observed_via_cohort_rpc=False)
        published=dict(stage='manifest_published',monotonic_ns=15,manifest_exists=True,manifest_sha256='a'*64,daemon_identities=identities)
        opened=dict(published,stage='open_complete_zero_registry',monotonic_ns=18,open_completed_monotonic_ns=16,inventory_completed_monotonic_ns=17,registry_observed=[])
        receipt=dict(schema='e5-startup-order-v3',phase='calibration',policy=dict(version=3,post_daemon_windows_floor_bytes=s.GIB),
            events=[before,after,ready,published,opened],daemon_start=dict(begin_ns=4,end_ns=5,status='PASS',manifest_absent_at_begin=True,daemon_pid=42,daemon_identities=identities))
        return receipt,dict(A=dict(monotonic_ns=9),B=dict(monotonic_ns=10),C=dict(monotonic_ns=11)),samples
    def run_case(self,change=lambda r,c,s:None):
        r,cpu,samples=self.fixture();change(r,cpu,samples)
        with tempfile.TemporaryDirectory() as directory:
            a=s.c.Audit(directory);s.verify_structure(a,r,cpu,samples);return [e['code'] for e in a.errors]
    def test_exact_order_and_pre4_post1(self):self.assertEqual(self.run_case(),[])
    def test_pre_start_floor_cannot_be_lowered(self):
        def change(r,c,p):r['events'][0]['sample']['windows_minimum_bytes']=s.GIB;p[0]['windows']['minimum_bytes']=s.GIB
        self.assertIn('STARTUP_DECLARED_FLOOR_OR_MANIFEST',self.run_case(change))
    def test_post_start_under_runtime_floor(self):
        def change(r,c,p):r['events'][1]['sample']['windows_available_bytes']=s.GIB-1;p[1]['windows']['available_bytes']=s.GIB-1
        self.assertIn('STARTUP_DECLARED_FLOOR_OR_MANIFEST',self.run_case(change))
    def test_raw_registry_not_empty(self):
        def change(r,c,p):r['events'][1]['registry_observed']=[{'pid':7}];p[1]['inventory']=[{'pid':7}]
        self.assertIn('CLOSED_DAEMON_REAL_REGISTRY_EMPTY',self.run_case(change))
    def test_cpu_preload_precedes_daemon(self):
        self.assertIn('ACTUAL_STARTUP_ORDER',self.run_case(lambda r,c,p:c['A'].update(monotonic_ns=4)))
    def test_manifest_published_early(self):
        self.assertIn('STARTUP_DECLARED_FLOOR_OR_MANIFEST',self.run_case(lambda r,c,p:r['events'][1].update(manifest_exists=True)))
    def test_pid_generation_changed(self):
        def change(r,c,p):r['events'][2]['daemon_identities']=copy.deepcopy(r['events'][2]['daemon_identities']);r['events'][2]['daemon_identities']['42']['starttime_ticks']=2
        self.assertIn('STARTUP_DAEMON_GENERATION',self.run_case(change))
    def test_summary_cannot_replace_raw_floor(self):
        self.assertIn('STARTUP_RAW_SAMPLE_BINDING',self.run_case(lambda r,c,p:r['events'][0]['sample'].update(windows_available_bytes=6*s.GIB)))


if __name__=='__main__':unittest.main()
