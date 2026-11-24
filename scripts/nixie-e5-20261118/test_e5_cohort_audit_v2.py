"""Small CPU-only adversarial resource and covered-compute audit fixtures."""
import copy
import json
from pathlib import Path
import tempfile
import unittest

import e5_cohort_audit_v2 as c


class WholeCaseTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.root=Path(self.tmp.name)
    def tearDown(self):self.tmp.cleanup()
    def write(self,path,value,lines=False):
        p=self.root/path;p.parent.mkdir(parents=True,exist_ok=True)
        p.write_text((''.join(json.dumps(r)+'\n' for r in value)) if lines else json.dumps(value))
    def codes(self,a):return [r['code'] for r in a.errors]
    def compute(self,mutate=lambda rows:None):
        enter=dict(event_type='cublas_enter',source='sidecar',pid=7,tid=7,symbol='cublasSgemm_v2',api='cublasSgemm_v2',
            context='0x123',primary_context='0x123',primary_context_verified=True,context_query_success=True,
            forward_path='/real/libcublas.so.12',forward_address='0x789',monotonic_ns=100,call_id=1,status=0,hybrid=True,reason='lease_held')
        exit=dict(enter,event_type='cublas_exit',monotonic_ns=110,reason='returned');rows=[enter,exit]
        mutate(rows);self.write('A.log',rows,True);a=c.Audit(self.root);c.compute_trace(a,'A',dict(pid=7));return a
    def test_compute_paired_success(self):self.assertEqual(self.compute().errors,[])
    def test_wrong_submit_thread(self):self.assertIn('CUBLAS_ACTUAL_OWNER',self.codes(self.compute(lambda r:r[0].update(tid=8))))
    def test_wrong_context(self):self.assertIn('CUBLAS_PRIMARY_CONTEXT',self.codes(self.compute(lambda r:r[0].update(context='0x456'))))
    def test_missing_exit(self):self.assertIn('CUBLAS_EXACT_ENTER_EXIT',self.codes(self.compute(lambda r:r.pop())))
    def test_nonzero_exit(self):self.assertIn('CUBLAS_ORIGINAL_DSO_OR_STATUS',self.codes(self.compute(lambda r:r[1].update(status=7))))
    def test_wrong_forward_dso(self):self.assertIn('CUBLAS_ORIGINAL_DSO_OR_STATUS',self.codes(self.compute(lambda r:r[0].update(forward_path='/fake/libnixiesidecar.so'))))
    def test_unleased_enter(self):self.assertIn('CUBLAS_PAIRED_LEASED_SUBMISSION',self.codes(self.compute(lambda r:r[0].update(reason='ordinary_passthrough'))))
    def test_duplicate_call_id(self):self.assertIn('CUBLAS_EXACT_ENTER_EXIT',self.codes(self.compute(lambda r:r.extend(copy.deepcopy(r)))))
    def resource(self,mutate=lambda data:None):
        actual=c.HERE/'e5-cohort-cpu-preload-01'
        names=('host-memory-checks.jsonl','resource-samples.jsonl','monitor/monitor-queries.jsonl',
               'monitor/persistent-probe/persistent-probe-receipts.jsonl')
        data={n:[json.loads(x) for x in (actual/n).read_text().splitlines() if x.strip()] for n in names}
        design=c.raw_json(actual/'design.json');cpu=c.raw_json(actual/'cpu-ready-identities.json');mutate(data)
        for n,rows in data.items():self.write(n,rows,True)
        self.write('monitor/monitor-identity.json',design['monitor_identity'])
        a=c.Audit(self.root);c.resource_stream(a,design,cpu);return a
    def test_real_preload_resource_trace(self):self.assertEqual(self.resource().errors,[])
    def test_sample_sequence_changed(self):
        self.assertIn('RESOURCE_SAMPLE_SEQUENCE',self.codes(self.resource(lambda d:d['resource-samples.jsonl'][0].update(number=2))))
    def test_resource_only_without_authorized_exit(self):
        self.assertIn('RESOURCE_ONLY_WITHOUT_EXIT_AUTHORITY',self.codes(self.resource(lambda d:d['resource-samples.jsonl'][0].update(ownership_scope='certified_role_exit_resource_only'))))
    def test_unknown_registry_client(self):
        def bad(d):d['resource-samples.jsonl'][0].update(inventory=[dict(pid=99999,allocations=[])],client_ownership=[dict(pid=99999,status='unowned')],resident_managed_bytes=0)
        self.assertIn('UNKNOWN_REGISTRY_CLIENT',self.codes(self.resource(bad)))
    def test_reused_process_generation(self):
        def bad(d):d['resource-samples.jsonl'][0].update(inventory=[dict(pid=382,allocations=[])],client_ownership=[dict(pid=382,status='owned-live',identity=dict(pid=382,role='A',child_pid=382,pgid=382,starttime_ticks=99999))],resident_managed_bytes=0)
        self.assertIn('REGISTRY_PROCESS_GENERATION_BINDING',self.codes(self.resource(bad)))
    def test_host_resource_floor(self):
        self.assertIn('HOST_FRESHNESS_FLOOR',self.codes(self.resource(lambda d:d['host-memory-checks.jsonl'][0].update(available_bytes=1))))
    def test_persistent_query_sequence(self):
        self.assertIn('PERSISTENT_MONITOR_SEQUENCE_IDENTITY',self.codes(self.resource(lambda d:d['monitor/persistent-probe/persistent-probe-receipts.jsonl'][1]['observation'].update(seq=0))))
    def test_bound_positive_control(self):
        path=c.HERE/'nvml-process-namespace-positive-control-v1.json';a=c.Audit(self.root)
        c.positive_control(a,path,c.sha_file(path));self.assertEqual(a.errors,[])
    def test_wrong_positive_control_hash(self):
        a=c.Audit(self.root);c.positive_control(a,c.HERE/'nvml-process-namespace-positive-control-v1.json','0'*64)
        self.assertIn('POSITIVE_CONTROL_HASH_CHANGED',self.codes(a))


if __name__=='__main__':unittest.main()
