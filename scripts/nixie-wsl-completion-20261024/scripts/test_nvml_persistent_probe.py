"""CPU-only V2 process protocol and fake-NVML failure tests."""
import json
import os
from pathlib import Path
import sys
import tempfile
import time
import unittest
from unittest import mock

import nvml_persistent_probe as m
from test_nvml_memory_probe import Library


def response(request,pid=None,start=None,end=None):
    now=time.monotonic_ns();kind=request['kind']
    r=dict(schema=m.SCHEMA,kind=kind,session=request['session'],seq=request['seq'],nonce=request['nonce'],
        probe_pid=os.getpid() if pid is None else pid,gpu_index=0,gpu_uuid='GPU-cpu-fixture',device_count=1,
        library_path=m.LIBRARY,status='OK',errors=[],query_start_ns=now if start is None else start,
        query_end_ns=now if end is None else end,memory_query_start_ns=now,memory_query_end_ns=now,
        calls=[dict(stage=s,nvml_result=0) for s in {'ready':m.INIT_STAGES,'memory':['nvmlDeviceGetMemoryInfo'],'shutdown':['nvmlShutdown']}[kind]])
    if kind=='memory':r.update(total_bytes=8*1024*m.MIB,free_bytes=2*1024*m.MIB,used_bytes=6*1024*m.MIB)
    return r


def fixture(session,behavior):
    request=dict(kind='ready',session=session,seq=0,nonce=session)
    def emit(x):print(json.dumps(x),flush=True)
    def stage(x):print(json.dumps(x),file=sys.stderr,flush=True)
    if behavior=='startup_hang':stage({'stage':'fixture_before_init'});time.sleep(60)
    emit(response(request))
    previous=None
    for line in sys.stdin:
        request=json.loads(line);kind=request['kind'];r=response(request)
        stage({'stage':'fixture_'+kind,'seq':request['seq'],'nonce':request['nonce']})
        if kind=='shutdown':
            if behavior=='shutdown_hang':time.sleep(60)
            if behavior=='shutdown_error':r.update(status='ERROR',errors=[{'code':9}])
            emit(r)
            if behavior=='shutdown_post_ack_hang':time.sleep(60)
            return 7 if behavior=='shutdown_nonzero' else 0
        if behavior=='memory_hang':time.sleep(60)
        if behavior=='partial_hang':print('{"schema":',end='',flush=True);time.sleep(60)
        if behavior=='bad_json':print('broken',flush=True);return 0
        if behavior=='double':print(json.dumps(r)+'\n'+json.dumps(r),flush=True);return 0
        if behavior=='wrong_nonce':r['nonce']='0'*32
        if behavior=='wrong_seq':r['seq']+=1
        if behavior=='wrong_uuid':r['gpu_uuid']='GPU-another-device'
        if behavior=='api_error':r.update(status='ERROR',errors=[{'code':4}])
        if behavior in ('gpu_exact_floor','gpu_below_floor'):
            r['free_bytes']=m.GPU_FLOOR_BYTES-(1 if behavior=='gpu_below_floor' else 0)
            r['used_bytes']=r['total_bytes']-r['free_bytes']
        if behavior=='exit':return 7
        if behavior=='replay' and previous is not None:emit(previous)
        else:emit(r)
        previous=r
    return 0


class PersistentTests(unittest.TestCase):
    def setUp(self):self.temp=tempfile.TemporaryDirectory();self.addCleanup(self.temp.cleanup)
    def start(self,behavior='normal',env=None):
        folder=Path(self.temp.name)/behavior
        argv=[sys.executable,'-S',str(Path(__file__).resolve()),'--fixture','{session}',behavior]
        p=m.PersistentProbe(folder,env=env,argv=argv,timeout_seconds=.35)
        self.addCleanup(p.close);return p

    def test_same_process_fresh_seq_nonce_and_shutdown(self):
        p=self.start();a=p._request('memory');b=p._request('memory')
        self.assertEqual(a['probe_pid'],b['probe_pid']);self.assertEqual((a['seq'],b['seq']),(1,2))
        self.assertNotEqual(a['nonce'],b['nonce']);self.assertGreaterEqual(b['query_start_ns'],a['query_end_ns'])
        p.close();self.assertEqual(p.child.returncode,0)
        rows=[json.loads(x) for x in p.receipt_path.read_text().splitlines()]
        self.assertEqual([x['operation'] for x in rows],['startup','memory','memory','shutdown'])

    def test_startup_timeout_has_stage_and_does_not_return_session(self):
        with self.assertRaises(m.ProbeError) as c:self.start('startup_hang')
        self.assertIn('fixture_before_init',c.exception.receipt['stderr_tail'])
        self.assertEqual(c.exception.reason,'startup_failed')

    def test_memory_timeout_poisoned_no_retry_and_stage_retained(self):
        p=self.start('memory_hang')
        with self.assertRaises(m.ProbeError) as c:p._request('memory')
        self.assertIn('fixture_memory',c.exception.receipt['stderr_tail'])
        self.assertIsNotNone(p.child.poll());self.assertTrue(p.poisoned)
        with self.assertRaisesRegex(m.ProbeError,'unusable'):p._request('memory')

    def test_partial_stdout_retained_on_timeout(self):
        p=self.start('partial_hang')
        with self.assertRaises(m.ProbeError) as c:p._request('memory')
        self.assertEqual(c.exception.receipt['partial_stdout'],'{"schema":')

    def test_malformed_duplicate_wrong_identity_error_and_early_exit(self):
        for behavior in ['bad_json','double','wrong_nonce','wrong_seq','wrong_uuid','api_error','exit']:
            with self.subTest(behavior=behavior):
                p=self.start(behavior)
                with self.assertRaises(m.ProbeError):p._request('memory')
                self.assertTrue(p.poisoned);p.close()

    def test_previous_success_cannot_satisfy_next_request(self):
        p=self.start('replay');p._request('memory')
        with self.assertRaises(m.ProbeError) as c:p._request('memory')
        self.assertIn('response_identity_mismatch',c.exception.receipt['cause'])

    def test_shutdown_failure_and_timeout_are_recorded(self):
        for behavior in ['shutdown_hang','shutdown_error','shutdown_post_ack_hang','shutdown_nonzero']:
            p=self.start(behavior)
            with self.assertRaises(m.ProbeError):p.close()
            self.assertIsNotNone(p.child.poll())
            rows=[json.loads(x) for x in p.receipt_path.read_text().splitlines()]
            self.assertFalse(rows[-1]['success']);self.assertEqual(rows[-1]['operation'],'shutdown')

    def test_daemon_flags_may_change_but_loader_environment_is_fixed(self):
        env=dict(os.environ,LD_LIBRARY_PATH='/cpu-test',NIXIE_MODE='before')
        p=self.start(env=env);changed=dict(env,NIXIE_MODE='after')
        with mock.patch.object(m,'parse_meminfo',return_value={'MemAvailable':2*1024*m.MIB,'SwapFree':0}):
            self.assertEqual(p.resources(env=changed)['gpu_free_bytes'],2*1024*m.MIB)
        with self.assertRaisesRegex(m.ProbeError,'environment_mismatch'):p.resources(env=dict(env,LD_LIBRARY_PATH='/other'))

    def test_ram_floor_and_malformed_ram_poison_session(self):
        p=self.start()
        with mock.patch.object(m,'parse_meminfo',return_value={'MemAvailable':m.RAM_FLOOR_BYTES-1,'SwapFree':0}):
            with self.assertRaisesRegex(m.ProbeError,'resource_safety_floor'):p.resources()
        self.assertTrue(p.poisoned)
        p.close()
        q=self.start('normal-again')
        with mock.patch.object(m,'parse_meminfo',side_effect=m.ProbeError('invalid_meminfo')):
            with self.assertRaisesRegex(m.ProbeError,'ram_query_failed'):q.resources()
        self.assertTrue(q.poisoned)

    def test_earlier_ram_start_consumes_same_deadline(self):
        p=self.start()
        with self.assertRaises(m.ProbeError):p._request('memory',start=time.monotonic_ns()-400_000_000)
        self.assertTrue(p.poisoned)

    def test_gpu_and_ram_exact_floors_pass_one_byte_below_gpu_fails(self):
        for behavior in ('gpu_exact_floor','gpu_below_floor'):
            p=self.start(behavior)
            with mock.patch.object(m,'parse_meminfo',return_value={'MemAvailable':m.RAM_FLOOR_BYTES,'SwapFree':0}):
                if behavior=='gpu_exact_floor':self.assertEqual(p.resources()['gpu_free_bytes'],m.GPU_FLOOR_BYTES)
                else:
                    with self.assertRaisesRegex(m.ProbeError,'resource_safety_floor'):p.resources()
                    self.assertTrue(p.poisoned)
            p.close()

    def test_no_context_no_implicit_start_or_cache(self):
        with self.assertRaisesRegex(m.ProbeError,'context_required'):m.resources()

    def test_concurrent_request_poisoned(self):
        p=self.start();p.lock.acquire()
        try:
            with self.assertRaisesRegex(m.ProbeError,'concurrent_probe_request'):p._request('memory')
        finally:p.lock.release()
        self.assertTrue(p.poisoned)
        with self.assertRaisesRegex(m.ProbeError,'unusable'):p._request('memory')

    def test_timestamp_call_chain_and_accounting_negatives(self):
        req=dict(kind='memory',session='s',seq=1,nonce='n')
        base=response(req,pid=123,start=110,end=140);base.update(memory_query_start_ns=120,memory_query_end_ns=130)
        self.assertEqual(m.validate_response(base,req,100,150,expected_pid=123)['free_bytes'],2*1024*m.MIB)
        for key,value in [('probe_pid',124),('gpu_index',False),('device_count',False),('nonce','old'),
             ('seq',True),('query_start_ns',99),('query_end_ns',151),('memory_query_end_ns',None),
             ('calls',[None]),('calls',[{'stage':'nvmlDeviceGetMemoryInfo','nvml_result':False}]),
             ('free_bytes',True),('free_bytes',0),('status','ERROR'),('errors',[1])]:
            with self.subTest(key=key,value=value):
                r=dict(base);r[key]=value
                with self.assertRaises(m.ProbeError):m.validate_response(r,req,100,150,expected_pid=123)

    def test_child_library_once_but_memory_query_every_time(self):
        lib=Library();events=[];owner=m.NvmlSession('s',loader=lambda _:lib,emit=events.append)
        ready=owner.perform(dict(kind='ready',seq=0,nonce='s'));self.assertEqual(ready['status'],'OK')
        for seq in (1,2):self.assertEqual(owner.perform(dict(kind='memory',seq=seq,nonce='x'))['status'],'OK')
        self.assertEqual(lib.seen.count('nvmlInit_v2'),1);self.assertEqual(lib.seen.count('nvmlDeviceGetMemoryInfo'),2)
        self.assertEqual(owner.perform(dict(kind='shutdown',seq=3,nonce='x'))['status'],'OK')
        memory_events=[x for x in events if x['stage']=='nvmlDeviceGetMemoryInfo']
        self.assertEqual([x['phase'] for x in memory_events],['begin','end','begin','end'])

    def test_child_every_failure_retains_stage_no_usable_bytes(self):
        for failure in m.INIT_STAGES+['nvmlDeviceGetMemoryInfo','nvmlShutdown']:
            lib=Library(fail=failure);events=[];owner=m.NvmlSession('s',loader=lambda _:lib,emit=events.append)
            r=owner.perform(dict(kind='ready',seq=0,nonce='s'))
            if failure not in m.INIT_STAGES:
                r=owner.perform(dict(kind='memory' if failure=='nvmlDeviceGetMemoryInfo' else 'shutdown',seq=1,nonce='x'))
            self.assertEqual(r['status'],'ERROR');self.assertNotIn('free_bytes',r)
            self.assertIn({'stage':failure,'nvml_result':9},r['calls'])
            self.assertTrue(any(e['stage']==failure and e.get('nvml_result')==9 for e in events))

    def test_deadline_cannot_be_increased(self):
        for x in (0,-1,3.001):
            with self.assertRaises(ValueError):m.PersistentProbe(Path(self.temp.name)/str(x),timeout_seconds=x)


if __name__=='__main__':
    if len(sys.argv)>1 and sys.argv[1]=='--fixture':raise SystemExit(fixture(sys.argv[2],sys.argv[3]))
    unittest.main(verbosity=2)
