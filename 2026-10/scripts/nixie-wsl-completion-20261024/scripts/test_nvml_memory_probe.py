"""CPU-only monitor contract tests. No real NVML library is loaded."""
import copy
import ctypes
import json
from pathlib import Path
import sys
import time
import unittest
from unittest import mock

import nvml_memory_probe as m


STAGES=['nvmlInit_v2','nvmlDeviceGetCount_v2','nvmlDeviceGetHandleByIndex_v2',
        'nvmlDeviceGetUUID','nvmlDeviceGetMemoryInfo','nvmlShutdown']


class Function:
    def __init__(self,fn):self.fn=fn
    def __call__(self,*args):return self.fn(*args)


class Library:
    def __init__(self,fail=None,code=9,count=1,handle=123,uuid=b'GPU-cpu-fixture',memory=None):
        self.seen=[]
        self.memory=memory or (8*m.MIB,5*m.MIB,3*m.MIB)
        def call(name,*args):
            self.seen.append(name)
            if name==fail:return code
            if name=='nvmlDeviceGetCount_v2':args[0]._obj.value=count
            elif name=='nvmlDeviceGetHandleByIndex_v2':args[1]._obj.value=handle
            elif name=='nvmlDeviceGetUUID':args[1].value=uuid
            elif name=='nvmlDeviceGetMemoryInfo':
                args[1]._obj.total,args[1]._obj.free,args[1]._obj.used=self.memory
            return 0
        for name in STAGES:setattr(self,name,Function(lambda *args,n=name:call(n,*args)))


def sample():
    ticks=iter([110,120,130,140])
    return m.probe_nvml('nonce',loader=lambda _:Library(),clock=lambda:next(ticks))


def receipt(s=None):
    return dict(returncode=0,stdout=json.dumps(sample() if s is None else s),stderr='',
                parent_start_ns=100,parent_end_ns=150,parent_duration_ns=50,timeout_seconds=3.0)


def meminfo(available=1536*m.MIB):
    return f'MemTotal: {8192*m.MIB//1024} kB\nMemAvailable: {available//1024} kB\nSwapTotal: 2048 kB\nSwapFree: 1024 kB\n'


class ProbeTests(unittest.TestCase):
    def assert_rejected(self,s,reason):
        with self.assertRaises(m.ProbeError) as context:m.validate_response(receipt(s),'nonce')
        self.assertEqual(context.exception.reason,reason)

    def test_success_abi_and_complete_chain(self):
        lib=Library();result=m.probe_nvml('nonce',loader=lambda _:lib)
        self.assertEqual(result['status'],'OK');self.assertEqual(lib.seen,STAGES)
        self.assertEqual(result['free_bytes'],5*m.MIB)
        self.assertEqual(ctypes.sizeof(m.NvmlMemory),24)
        self.assertEqual([getattr(m.NvmlMemory,k).offset for k in ('total','free','used')],[0,8,16])
        self.assertEqual(lib.nvmlDeviceGetMemoryInfo.restype,ctypes.c_int)
        self.assertEqual(m.validate_response(receipt(),'nonce')['free_bytes'],5*m.MIB)

    def test_every_nvml_error_is_unusable_including_shutdown(self):
        for stage in STAGES:
            with self.subTest(stage=stage):
                lib=Library(fail=stage,code=9);result=m.probe_nvml('nonce',loader=lambda _:lib)
                self.assertEqual(result['status'],'ERROR');self.assertNotIn('free_bytes',result)
                self.assertIn(dict(stage=stage,nvml_result=9),result['calls'])
                self.assertEqual('nvmlShutdown' in lib.seen,stage!='nvmlInit_v2')

    def test_missing_library_and_symbol(self):
        for loader in (mock.Mock(side_effect=OSError('absent')),lambda _:object()):
            result=m.probe_nvml('nonce',loader=loader)
            self.assertEqual(result['status'],'ERROR');self.assertNotIn('free_bytes',result)
            self.assertEqual(result['calls'],[])

    def test_no_device_null_handle_bad_uuid_impossible_memory(self):
        fixtures=[Library(count=0),Library(handle=0),Library(uuid=b'bad'),Library(uuid=b'GPU-\xffxxx'),
                  Library(memory=(100,60,30)),Library(memory=(100,101,0)),Library(memory=(0,0,0)),
                  Library(memory=(2**64-1,2**64-1,0))]
        for lib in fixtures:
            result=m.probe_nvml('nonce',loader=lambda _:lib)
            self.assertEqual(result['status'],'ERROR');self.assertNotIn('free_bytes',result)
            self.assertEqual(lib.seen[-1],'nvmlShutdown')

    def test_error_status_and_nonce_never_authorize(self):
        for key,value,reason in [('nonce','old','probe_identity_mismatch'),('schema','old','probe_identity_mismatch'),
             ('source','cached','probe_identity_mismatch'),('status','ERROR','probe_reported_error'),
             ('errors',[{'stage':'failure'}],'probe_reported_error')]:
            s=sample();s[key]=value;self.assert_rejected(s,reason)

    def test_gpu_identity_must_be_exact_and_positive(self):
        for key,value in [('gpu_index',1),('gpu_index',False),('gpu_index','0'),('device_count',0),
              ('device_count',True),('probe_pid',0),('probe_pid',True),('gpu_uuid','GPU-'),
              ('gpu_uuid',None),('library_path','other')]:
            s=sample();s[key]=value
            self.assert_rejected(s,'wrong_gpu_index' if key=='gpu_index' else 'invalid_gpu_identity')

    def test_missing_nonzero_reordered_and_malformed_call_chain(self):
        for calls in [None,[],[None],STAGES,[{'stage':x,'nvml_result':0} for x in reversed(STAGES)],
                      [{'stage':x,'nvml_result':1 if x==STAGES[-1] else 0} for x in STAGES],
                      [{'stage':x,'nvml_result':False} for x in STAGES]]:
            s=sample();s['calls']=calls;self.assert_rejected(s,'incomplete_nvml_success_chain')

    def test_old_future_missing_and_misordered_time(self):
        for key,value in [('query_start_ns',99),('query_end_ns',151),('memory_query_start_ns',None),
                          ('memory_query_end_ns',110),('query_end_ns',-1),('query_start_ns',True)]:
            s=sample();s[key]=value;self.assert_rejected(s,'stale_or_invalid_probe_timestamps')
        r=receipt();r['parent_end_ns']=3_000_000_101
        with self.assertRaisesRegex(m.ProbeError,'stale_or_invalid'):m.validate_response(r,'nonce')

    def test_invalid_memory_and_bool_are_not_measurements(self):
        for total,free,used in [(100,60,30),(100,60,41),(100,101,0),(0,0,0),(100,True,99),
                              (100,-1,101),(100,50.0,50),(2**64-1,2**64-1,0)]:
            s=sample();s.update(total_bytes=total,free_bytes=free,used_bytes=used)
            self.assert_rejected(s,'invalid_memory_accounting')

    def test_nonzero_exit_and_invalid_or_multiple_json(self):
        for body in ['', 'null','[]','broken',json.dumps(sample())+'\n{}']:
            r=receipt();r['stdout']=body
            with self.assertRaisesRegex(m.ProbeError,'invalid_probe_json'):m.validate_response(r,'nonce')
        r=receipt();r['returncode']=1
        with self.assertRaisesRegex(m.ProbeError,'probe_nonzero_exit'):m.validate_response(r,'nonce')

    def test_ram_parsing_requires_complete_consistent_kib(self):
        self.assertEqual(m.parse_meminfo(meminfo())['MemAvailable'],m.RAM_FLOOR_BYTES)
        for body in ['',meminfo().replace('kB','MB'),meminfo()+'MemAvailable: 1 kB\n',
                     meminfo().replace('SwapFree: 1024','SwapFree: 9999'),meminfo(9000*m.MIB),
                     meminfo().replace('MemAvailable:','Other:')]:
            with self.assertRaises(m.ProbeError):m.parse_meminfo(body)

    def invoke_resources(self,free,available,ticks=(100,110,200)):
        with mock.patch.object(m,'query_isolated',return_value={'free_bytes':free}),\
             mock.patch.object(Path,'read_text',return_value=meminfo(available)),\
             mock.patch.object(m.time,'monotonic_ns',side_effect=ticks):
            return m.resources()

    def test_exact_floors_pass_and_below_floors_fail(self):
        r=self.invoke_resources(m.GPU_FLOOR_BYTES,m.RAM_FLOOR_BYTES)
        self.assertEqual(r['gpu_free_bytes'],m.GPU_FLOOR_BYTES)
        with self.assertRaisesRegex(m.ProbeError,'gpu_safety_floor'):
            self.invoke_resources(m.GPU_FLOOR_BYTES-1,m.RAM_FLOOR_BYTES)
        with self.assertRaisesRegex(m.ProbeError,'ram_safety_floor'):
            self.invoke_resources(m.GPU_FLOOR_BYTES,m.RAM_FLOOR_BYTES-1024)

    def test_combined_ram_and_gpu_age_does_not_extend_three_seconds(self):
        with self.assertRaisesRegex(m.ProbeError,'combined_resource_query_stale'):
            self.invoke_resources(m.GPU_FLOOR_BYTES,m.RAM_FLOOR_BYTES,(100,110,3_000_000_101))

    def test_cpu_subprocess_hang_times_out_without_hardware(self):
        start=time.monotonic()
        with self.assertRaisesRegex(m.ProbeError,'query_timeout'):
            m._run_bounded([sys.executable,'-I','-S','-c','import time; time.sleep(60)'],timeout_seconds=.1)
        self.assertLess(time.monotonic()-start,2)

    def test_cpu_subprocess_success_and_no_preload(self):
        result=m._run_bounded([sys.executable,'-I','-S','-c',
                  'import os; print(os.environ.get("LD_PRELOAD","ABSENT"))'],env={'LD_PRELOAD':'not-a-library'})
        self.assertEqual(result['returncode'],0);self.assertEqual(result['stdout'].strip(),'ABSENT')

    def test_deadline_rejects_bad_limits_spawn_failure_and_oversized_output(self):
        for limit in [0,-1,3.1]:
            with self.assertRaises(ValueError):m._run_bounded([],timeout_seconds=limit)
        with self.assertRaisesRegex(m.ProbeError,'probe_spawn_failed'):
            m._run_bounded(['/definitely/absent/nixie-cpu-fixture'])
        with self.assertRaisesRegex(m.ProbeError,'oversized_probe_output'):
            m._run_bounded([sys.executable,'-I','-S','-c','print("x"*65537)'])


if __name__=='__main__':unittest.main(verbosity=2)
