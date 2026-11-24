import copy
import contextlib
import io
import os
import unittest
from overlap_analyze import measure
from overlap_probe import advance_checksum, verify_checksums, emit


def fixture(pid=1,task=1,dual=True,overlap=True):
    kernels=[]
    for lane in range(2 if dual else 1):
        start=100+lane*(10 if overlap else 100)
        kernels.append(dict(pid=pid,task=task,round=0,lane=lane,begin_device_ns=start,
            end_device_ns=start+80,samples=[[start+10,0,2],[start+40,0,3]],
            sample_count=2,sample_capacity_exhausted=False,checksum_validated=True))
    return dict(status='PASS',metadata=dict(gpu_uuid_bytes='123',rounds=1,
        compiler=dict(source_sha256='abc',target='sm_120',jit_ptx=False)),kernels=kernels)


class ConservativeOverlapTests(unittest.TestCase):
    def test_dual_stream_intersection_stays_unknown(self):
        r,_,_=measure([fixture()],'dual-stream',{'1':0})
        self.assertEqual(r['data_status'],'VALID_DEVICE_DIAGNOSTIC')
        self.assertGreater(r['candidate_envelope_overlap_ns'],0)
        self.assertEqual(r['actual_simultaneous_sm_execution'],'UNKNOWN')
    def test_single_stream_intersection_rejected(self):
        r,_,_=measure([fixture()],'single-stream-pair',{'1':0})
        self.assertEqual(r['data_status'],'INVALID_OR_INCOMPLETE')
    def test_single_stream_serial_pass(self):
        r,_,_=measure([fixture(overlap=False)],'single-stream-pair',{'1':0})
        self.assertEqual(r['data_status'],'VALID_DEVICE_DIAGNOSTIC')
        self.assertEqual(r['candidate_envelope_overlap_ns'],0)
    def test_distinct_pid_overlap_is_not_proof(self):
        r,_,_=measure([fixture(1,1,False),fixture(2,2,False)],'two-process',{'1':0,'2':0})
        self.assertEqual(r['data_status'],'VALID_DEVICE_DIAGNOSTIC')
        self.assertEqual(r['actual_simultaneous_sm_execution'],'UNKNOWN')
    def test_wrong_uuid(self):
        a=fixture(1,1,False);b=fixture(2,2,False);b['metadata']['gpu_uuid_bytes']='other'
        r,_,_=measure([a,b],'two-process',{'1':0,'2':0})
        self.assertEqual(r['data_status'],'INVALID_OR_INCOMPLETE')
    def test_missing_worker(self):
        r,_,_=measure([fixture(1,1,False)],'two-process',{'1':0,'2':0})
        self.assertEqual(r['data_status'],'INVALID_OR_INCOMPLETE')
    def test_exit_failure(self):
        r,_,_=measure([fixture()],'dual-stream',{'1':1})
        self.assertEqual(r['data_status'],'INVALID_OR_INCOMPLETE')
    def test_backwards_samples(self):
        f=fixture();f['kernels'][0]['samples'].reverse()
        r,_,_=measure([f],'dual-stream',{'1':0})
        self.assertEqual(r['data_status'],'INVALID_OR_INCOMPLETE')
    def test_saturated_buffer(self):
        f=fixture();f['kernels'][0]['sample_capacity_exhausted']=True
        r,_,_=measure([f],'dual-stream',{'1':0})
        self.assertEqual(r['data_status'],'INVALID_OR_INCOMPLETE')
    def test_missing_checksum(self):
        f=fixture();f['kernels'][0]['checksum_validated']=False
        r,_,_=measure([f],'dual-stream',{'1':0})
        self.assertEqual(r['data_status'],'INVALID_OR_INCOMPLETE')
    def test_checksum_affine_jump_matches_naive(self):
        value=13
        for _ in range(1024):value=(value*2862933555777941757+3037000493)&((1<<64)-1)
        self.assertEqual(advance_checksum(13,1024),value)
    def test_checksum_mutation_fails(self):
        good=advance_checksum(2,128)
        verify_checksums([[10,0,good,1]],1)
        with self.assertRaises(RuntimeError):verify_checksums([[10,0,good+1,1]],1)
    def test_emitter_accepts_kernel_pid(self):
        with contextlib.redirect_stdout(io.StringIO()):
            row=emit('kernel_complete',pid=os.getpid(),round=0)
        self.assertEqual(row['pid'],os.getpid())
        self.assertEqual(row['event'],'kernel_complete')


if __name__=='__main__':unittest.main()
