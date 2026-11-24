"""CPU-only tests of extracted pure v2 predicates; no controller imports/runs."""
import ast
import copy
import hashlib
import json
from pathlib import Path
import posixpath
import unittest

BASE=Path(__file__).resolve().parent
source=ast.parse((BASE/'e5_cohort_case_v2.py').read_text())
names={'complete_trace_prefix','covered_compute_prefix','required_symbol_bindings'}
namespace=dict(json=json,hashlib=hashlib,Path=Path)
exec(compile(ast.Module(body=[node for node in source.body if isinstance(node,ast.FunctionDef) and node.name in names],type_ignores=[]),'<pure compute predicates>','exec'),namespace)
parse=namespace['complete_trace_prefix'];proof=namespace['covered_compute_prefix'];bindings=namespace['required_symbol_bindings']
DSO='/nvidia/libcublas.so.12'


def fixture():
    primary=dict(event_type='e5_credit',phase='primary_context_verified',role='A',pid=11,starttime_ticks=12,session_id='s',
        monotonic_ns=1,extra=dict(current=5,primary=5,device=0,checked_on_each_covered_submission=True))
    rows=[primary]
    for i,api in enumerate(('cublasSgemm_v2','cublasGetStream_v2','cublasGetPointerMode_v2'),2):
        rows.append(dict(event_type='cublas_resolve',pid=11,tid=11,hybrid=True,status=0,context_query_success=True,
            symbol=api,api=api,forward_path=DSO,forward_address='0x99',monotonic_ns=i,reason='versioned_DSO_RTLD_NOLOAD'))
    enter=dict(event_type='cublas_enter',pid=11,tid=11,hybrid=True,status=0,context_query_success=True,primary_context_verified=True,
        context='0x5',primary_context='0x5',symbol='cublasSgemm_v2',api='cublasSgemm_v2',forward_path=DSO,forward_address='0x99',
        monotonic_ns=5,reason='lease_held',call_id=1)
    rows.extend([enter,dict(enter,event_type='cublas_exit',reason='returned',monotonic_ns=6)])
    for i,row in enumerate(rows,1):row['_line']=i
    return rows


def check(rows,**kw):return proof(rows,'A',dict(pid=11,starttime_ticks=12),'s',{DSO:'a'*64},canonical_path=posixpath.normpath,**kw)
def bound():
    required=('cudaMalloc','cudaFree','cudaMemcpy','cudaLaunchKernel','cudaDeviceSynchronize','cublasSgemm_v2','cublasGemmEx')
    result={name:dict(path='/sidecar.so',file_sha256='b'*64) for name in required}
    result['cublasSetStream_v2']=dict(unresolved='not visible through CDLL(None)')
    return result


class PrefixFixtures(unittest.TestCase):
    def test_unresolved_setter_only_acceptable_with_real_compute_proof(self):
        row=bindings(bound(),'/sidecar.so','b'*64)
        self.assertIn('unresolved',row['setter_observation']);self.assertEqual(check(fixture())['completed_pairs'],1)
        with self.assertRaises(ValueError):check([])
    def test_missing_required_compute_hook_rejected(self):
        row=bound();del row['cublasSgemm_v2']
        with self.assertRaises(ValueError):bindings(row,'/sidecar.so','b'*64)
    def test_no_complete_compute_cannot_be_accepted_as_inflight(self):
        with self.assertRaises(ValueError):check(fixture()[:-1],allow_inflight=True)
    def test_completed_pair_plus_last_inflight_allowed_only_at_C_snapshot(self):
        rows=fixture();rows.append(dict(rows[-2],call_id=2,monotonic_ns=7,_line=7))
        self.assertEqual(check(rows,allow_inflight=True)['inflight_call_ids'],[2])
        with self.assertRaises(ValueError):check(rows)
    def test_nonzero_exit_rejected(self):
        rows=fixture();rows[-1]['status']=13
        with self.assertRaises(ValueError):check(rows)
    def test_wrong_owner_rejected(self):
        rows=fixture();rows[-1]['tid']=99
        with self.assertRaises(ValueError):check(rows)
    def test_wrong_primary_rejected(self):
        rows=fixture();rows[-2]['primary_context']='0x6'
        with self.assertRaises(ValueError):check(rows)
    def test_unfrozen_forward_path_rejected(self):
        rows=fixture();rows[-2]['forward_path']='/other/libcublas.so.12'
        with self.assertRaises(ValueError):check(rows)
    def test_any_reject_fails(self):
        rows=fixture();rows.append(dict(rows[-1],event_type='cublas_reject'))
        with self.assertRaises(ValueError):check(rows)
    def test_missing_actual_stream_getter_resolve_rejected(self):
        rows=[r for r in fixture() if r.get('symbol')!='cublasGetStream_v2']
        with self.assertRaises(ValueError):check(rows)
    def test_incomplete_line_is_not_treated_as_evidence(self):
        raw=b''.join((json.dumps(r)+'\n').encode() for r in fixture())+b'{"event_type":"cublas_exit"'
        rows,meta=parse(raw);self.assertEqual(check(rows)['completed_pairs'],1);self.assertGreater(meta['ignored_incomplete_tail_bytes'],0)
    def test_actual_failed_v1_A_still_has_38_valid_compute_pairs(self):
        # Only the actual saved prefix is read. This does not turn failed cal01
        # into a passed cohort or verify live DSO bytes on Windows.
        root=BASE/'e5-cohort-cal-wait-steady-r1-01';rows,_=parse((root/'A.log').read_bytes());identity=json.loads((root/'A/cpu-ready.json').read_text())
        libraries={posixpath.normpath(r['forward_path']):'0'*64 for r in rows if r.get('event_type')=='cublas_resolve'}
        result=proof(rows,'A',identity,identity['session_id'],libraries,canonical_path=posixpath.normpath)
        self.assertEqual(result['completed_pairs'],38)


if __name__=='__main__':unittest.main()
