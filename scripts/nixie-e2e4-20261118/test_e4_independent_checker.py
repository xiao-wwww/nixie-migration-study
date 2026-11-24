"""Small CPU-only negative audits; these are not experiment evidence."""
import copy
import hashlib
import json
from pathlib import Path
import struct
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
import e4_independent_checker as c


class E4AuditTests(unittest.TestCase):
    def test_affine_all_elements_matches_loop(self):
        mask = (1 << 64) - 1
        raw = bytearray()
        for gid in range(32):
            x = 51 + gid + 1
            for _ in range(128):
                x = (x * 2862933555777941757 + 3037000493) & mask
            raw.extend(struct.pack('<Q', x))
        self.assertEqual(c.expected_a_digest('compute', 20, 51, 32, 1, 1, 4096), hashlib.sha256(raw).hexdigest())

    def test_memory_nondivisible_tail_all_elements(self):
        total, seed, size, passes = 256, 21, 1013, 3
        raw = b''.join(struct.pack('<Q', sum((i + seed) & 255 for i in range(gid, size, total)) * passes) for gid in range(total))
        self.assertEqual(c.expected_a_digest('memory', seed, 0, total, 1, passes, size), hashlib.sha256(raw).hexdigest())

    def request_fixture(self):
        plan = dict(grid=2, threads=128, requests=200, arrival_offsets_ns=[i * 10 for i in range(200)],
                    kind='compute', managed_bytes=64*c.MIB, tag_base=300000, iterations=1,
                    memory_passes=1, memory_payload_bytes=32*c.MIB)
        records, arrivals = [], []
        for i in range(200):
            scheduled = 1000 + i * 10
            arrival = dict(request_id=i, scheduled_ns=scheduled, emitted_ns=scheduled+1, epoch_ns=1000)
            arrivals.append(arrival)
            digest = c.expected_a_digest('compute', 20, 300000+i*256, 256, 1, 1, 32*c.MIB)
            records.append(dict(arrival, pid=42, seed=20, workload='compute', grid=2, threads=128,
                tag=300000+i*256, iterations=1, memory_passes=1, visible_ns=scheduled+2,
                launch_start_ns=scheduled+3, launch_return_ns=scheduled+4, sync_end_ns=scheduled+5,
                verification_start_ns=4000, verification_end_ns=4500, output_sha256=digest,
                expected_output_sha256=digest, full_output_verified=True, checksum_validated=True,
                output_elements=256, mad_operations=32768, memory_read_bytes=0))
        return records, arrivals, plan

    def check_requests(self, edit=None):
        rows, arrivals, plan = self.request_fixture()
        if edit:
            edit(rows, arrivals, plan)
        return c.verify_a_requests(rows, arrivals, plan, 42, 20, 1000, 3500)[0]

    def test_complete_requests_pass(self):
        self.assertEqual(self.check_requests().status, 'PASS')

    def test_missing_request_retains_denominator(self):
        result = self.check_requests(lambda r,a,p:r.pop())
        self.assertTrue(any(x['code']=='A_REQUEST_DENOMINATOR_INVALID' for x in result.missing))

    def test_self_declared_wrong_output_rejected(self):
        result = self.check_requests(lambda r,a,p:r[7].update(output_sha256='a'*64,expected_output_sha256='a'*64))
        self.assertEqual(result.status, 'FAIL')

    def test_shifted_external_arrival_rejected(self):
        result = self.check_requests(lambda r,a,p:a[5].update(scheduled_ns=1000))
        self.assertEqual(result.status, 'FAIL')

    def test_verification_inside_window_rejected(self):
        result = self.check_requests(lambda r,a,p:r[0].update(verification_start_ns=1001))
        self.assertEqual(result.status, 'FAIL')

    def test_no_per_copy_progress_gate_added(self):
        self.assertEqual(self.check_requests().status, 'PASS')

    def resume_fixture(self):
        request = dict(operation_id='s-1',session_id='s',pause_mode='global',action='evict',observer={'pid':11},victim={'pid':22})
        ack = dict(protocol_version=1,session_id='s',operation_id='s-1',pid=11,device=0,action='Enable',was_running=False,
                   sequence=None,sync_success=False,default_stream_pending=None,single_host_thread=True,
                   sealed_scope='independent-default-stream-single-submit-v1',active_leases=2)
        event = dict(event_type='bounded_transfer',operation_id='s-1',phase='observer_resume',monotonic_ns=50,
                     extra=dict(pid=11,ack=ack,active_pids=[11]))
        return [event],request,dict(copy_end={'monotonic_ns':40},complete={'monotonic_ns':60})

    def test_actual_enable_semantics_allow_active_leases(self):
        self.assertEqual(c.verify_resume(*self.resume_fixture()).status,'PASS')

    def test_global_missing_resume_not_pass(self):
        events,request,receipt=self.resume_fixture()
        self.assertEqual(c.verify_resume([],request,receipt).status,'NOT_COVERED')

    def test_early_global_resume_rejected(self):
        events,request,receipt=self.resume_fixture();events[0]['monotonic_ns']=39
        self.assertEqual(c.verify_resume(events,request,receipt).status,'FAIL')

    def test_global_eviction_must_not_resume_b(self):
        events,request,receipt=self.resume_fixture();events[0]['extra']['active_pids']=[11,22]
        self.assertEqual(c.verify_resume(events,request,receipt).status,'FAIL')

    def test_enable_cannot_be_disguised_disable_ack(self):
        events,request,receipt=self.resume_fixture();events[0]['extra']['ack']['action']='Disable'
        self.assertEqual(c.verify_resume(events,request,receipt).status,'FAIL')

    def test_exact_binding_path_rejects_old_same_filename(self):
        expected='/home/biubiu/nixie-experiments/e2e4-isolated-source-20261118-01'
        design=dict(session_id='s',build_manifest_sha256='b',source_manifest_sha256='c')
        build=dict(status='PASS',source_root=expected,source_manifest_sha256='c',binary_sha256={
            'nixie':'736079ee018a6e8a92d3f9939f66e0fa709e3293cb9eb60fbc724e2363fb8b1d',
            'libnixiesidecar.so':'f95c17f10c894b5fd51ae9fc87110bbb3d9e2753e85bbad7d954499bc30d64f1'})
        ready={r:dict(session_id='s',sealed_scope='independent-default-stream-single-submit-v1',default_stream=True,
            submitting_threads=1,bindings={n:dict(path=expected+'/target/release/libnixiesidecar.so') for n in c.CRITICAL_BINDINGS}) for r in ['A','B']}
        self.assertEqual(c.verify_provenance(design,ready,build,{'source_root':expected},'b','c').status,'PASS')
        ready['A']['bindings']['cudaMemcpy']['path']='/home/biubiu/Nixie/target/release/libnixiesidecar.so'
        self.assertEqual(c.verify_provenance(design,ready,build,{'source_root':expected},'b','c').status,'FAIL')

    def test_full_b_digest_matches_direct_expected_bytes(self):
        states,outputs=c.expected_b_digests(16,20,0,False,65536,128)
        raw=bytes(32)+(bytes((i+20)&255 for i in range(256))*(8*c.MIB//256))[32:]
        self.assertEqual(states[0],hashlib.sha256(raw).hexdigest())
        self.assertEqual(outputs[0],hashlib.sha256(bytes(32)).hexdigest())

    def test_raw_readback_corruption_cannot_pass_claimed_hash(self):
        plan=dict(grid=2,threads=2,requests=1,output_slot_bytes=80,state_bytes=32*c.MIB,
                  result_buffer_bytes=32*c.MIB,memory_payload_bytes=32*c.MIB,managed_bytes=64*c.MIB)
        data=struct.pack('<QQQQQQQQQQ',1,2,3,4,1,2,0,1,2,1)
        row=dict(request_id=0,output_slot_offset=0,output_sha256=hashlib.sha256(data[:32]).hexdigest(),
                 verification_start_ns=100,readback_end_ns=110,verification_end_ns=120)
        verification=dict(status='PASS',verified_requests=1,slot_bytes=80,output_elements=4,grid=2,threads=2,
            verified_bytes=80,raw_output_sha256=hashlib.sha256(data).hexdigest(),verification_start_ns=100,
            readback_end_ns=110,verification_end_ns=130)
        self.assertEqual(c.verify_output_slots(data,verification,[row],plan).status,'PASS')
        corrupted=bytes([data[0]^1])+data[1:]
        verification['raw_output_sha256']=hashlib.sha256(corrupted).hexdigest()
        result=c.verify_output_slots(corrupted,verification,[row],plan)
        self.assertEqual(result.status,'FAIL')
        self.assertTrue(any(x['code']=='A_OUTPUT_DIGEST_DIFFERS_FROM_RAW_READBACK' for x in result.errors))

    def test_profile_allows_seed_but_binds_work_and_timing(self):
        design=dict(A=dict(kind='compute',tag_base=300000,grid=128,threads=128,arrival_offsets_ns=[0,10]),
            B=dict(logical_buffers=2),size_mib=16,fixed_window={'end':2300},shmem_mib=1536,managed_mib=4096,
            hostmem_mib=256,hostmem_burst_mib=0,max_active=2,quantum_ms=250,build_manifest_sha256='b',
            source_manifest_sha256='s',script_sha256={'worker':'w'},measurement_policy=c.POLICY,seed=20,repeat=1,phase='calibration')
        original=c.workload_profile(design)[1]
        design.update(seed=24,repeat=5,phase='formal',session_id='new');design['A']['tag_base']=340000
        self.assertEqual(c.workload_profile(design)[1],original)
        design['A']['threads']=256
        self.assertNotEqual(c.workload_profile(design)[1],original)

    def test_all_135_unexecuted_are_retained(self):
        cases=[]
        for k in c.KINDS:
            for s in c.SIZES:
                for r in range(1,6):
                    for m in c.MODES:
                        cases.append(dict(case_id=f'{k}-{s}-{r}-{m}',root=f'missing-{k}-{s}-{r}-{m}',
                            a_kind=k,size_mib=s,repeat=r,seed=19+r,mode=m,phase='formal'))
        with tempfile.TemporaryDirectory() as tmp:
            path=Path(tmp)/'manifest.json'
            path.write_text(json.dumps(dict(schema='e4-batch-v1',phase='formal',measurement_policy=c.POLICY,cases=cases)))
            result=c.audit_batch(path)
        self.assertEqual(result['status'],'INCOMPLETE')
        self.assertEqual(result['status_counts'],{'UNEXECUTED':135})
        self.assertEqual(len(result['paired_triplets']),45)
        self.assertEqual(result['original_planned_cases'],135)
        self.assertEqual(result['qualified_complete_triplets'],0)

    def test_calibration_is_27_not_formal_completion(self):
        cases=[dict(case_id=f'{k}-{s}-{m}',root=f'missing-{k}-{s}-{m}',a_kind=k,size_mib=s,repeat=1,seed=20,mode=m,phase='calibration')
               for k in c.KINDS for s in c.SIZES for m in c.MODES]
        with tempfile.TemporaryDirectory() as tmp:
            path=Path(tmp)/'manifest.json'
            path.write_text(json.dumps(dict(schema='e4-batch-v1',phase='calibration',measurement_policy=c.POLICY,cases=cases)))
            result=c.audit_batch(path)
        self.assertEqual(result['status_counts'],{'UNEXECUTED':27})
        self.assertTrue(all(g['status']=='FAIL' for g in result['size_calibration_gates'].values()))
        self.assertEqual(result['original_planned_cases'],135)


if __name__=='__main__':
    unittest.main()
