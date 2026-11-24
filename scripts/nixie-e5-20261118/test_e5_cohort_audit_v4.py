"""Bounded independent raw forward-resolution fixtures; no CUDA imports."""
import hashlib
import json
import unittest
import e5_cohort_audit_v4 as c
import test_e5_cohort_audit_v3 as previous
import test_e5_cohort_audit_v2 as base

base.c=c
previous.c=c


class WholeCaseV4Tests(previous.WholeCaseV3Tests):
    def forward(self,change=lambda rows,proof:None):
        libs={'/real/libcublas.so.12':'a'*64,'/real/libcublasLt.so.12':'b'*64}
        rows=[dict(event_type='e5_credit',phase='primary_context_verified',role='A',pid=7,starttime_ticks=8,session_id='s',monotonic_ns=1,extra=dict(primary=291))]
        for i,api in enumerate(('cublasSgemm_v2','cublasGetStream_v2','cublasGetPointerMode_v2'),2):
            rows.append(dict(event_type='cublas_resolve',symbol=api,api=api,forward_path='/real/libcublas.so.12',forward_address=hex(100+i),monotonic_ns=i))
        entry=dict(event_type='cublas_enter',symbol='cublasSgemm_v2',api='cublasSgemm_v2',call_id=1,forward_path='/real/libcublas.so.12',forward_address=hex(102),monotonic_ns=5,primary_context='0x123')
        rows.extend([entry,dict(entry,event_type='cublas_exit',monotonic_ns=6)])
        proof=dict(status='PASS',role='A',stage='warm-ready',forward_libraries=libs,owner_tid=7,check_start_ns=10,check_end_ns=11,
            log_prefix_file='A/compute-prefix-warm-ready.log',completed_pairs=1,primary_context=291,
            pairs=[dict(entry_line=5,exit_line=6,call_id=1,api='cublasSgemm_v2',enter_ns=5,exit_ns=6,forward_path='/real/libcublas.so.12',forward_sha256='a'*64)])
        change(rows,proof);raw=''.join(json.dumps(r)+'\n' for r in rows).encode();proof.update(prefix_bytes=len(raw),prefix_sha256=hashlib.sha256(raw).hexdigest())
        self.write('A/compute-proof-warm-ready-v2.json',proof);(self.root/proof['log_prefix_file']).write_bytes(raw);(self.root/'A.log').write_bytes(raw)
        a=c.Audit(self.root);c.forward_trace_proof(a,'A',dict(pid=7,starttime_ticks=8),dict(session_id='s',forward_library_sha256=libs));return a
    def test_external_dso_and_getter_chain(self):self.assertEqual(self.forward().errors,[])
    def test_prefix_dso_digest_tamper(self):
        self.assertIn('COMPUTE_PREFIX_PAIR_RAW_IDENTITY',self.codes(self.forward(lambda r,p:p['pairs'][0].update(forward_sha256='c'*64))))
    def test_getter_not_resolved(self):
        self.assertIn('ACTUAL_COMPUTE_PREFLIGHT_GETTER_RESOLUTION',self.codes(self.forward(lambda r,p:r[2].update(symbol='unknown'))))
    def test_prior_compute_resolution_wrong_address(self):
        self.assertIn('ACTUAL_COMPUTE_UNIQUE_PRIOR_RESOLVE',self.codes(self.forward(lambda r,p:r[1].update(forward_address='0x999'))))
    def test_primary_receipt_disagrees(self):
        self.assertIn('FORWARD_PROOF_PRIMARY_IDENTITY',self.codes(self.forward(lambda r,p:r[0]['extra'].update(primary=999))))


if __name__=='__main__':unittest.main()
