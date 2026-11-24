"""CPU-only extraction of the new dispatch boundary; no controller import or GPU."""
import ast
import copy
import json
from pathlib import Path
import subprocess
import tempfile
import textwrap
import threading
import time
import traceback
from types import SimpleNamespace

HERE=Path(__file__).resolve().parent
tree=ast.parse((HERE/'e4_case_v2.py').read_text())
main=next(n for n in tree.body if isinstance(n,ast.FunctionDef) and n.name=='main')
operation=next(n for n in main.body if isinstance(n,ast.FunctionDef) and n.name=='command_operation')
definition='def make():\n    operation_thread=None\n'+textwrap.indent(ast.unparse(operation),'    ')+'\n    return command_operation\n'


def exercise(mode):
    saved={};log=[];active=0
    with tempfile.TemporaryDirectory(prefix='nixie-e4-dispatch-cpu-') as temp:
        root=Path(temp);folder=root/'rounds';folder.mkdir()
        scheduled=time.monotonic_ns()+200_000_000
        request=dict(session_id='cpu',operation_id='cpu-1',sequence=1,action='evict',pause_mode='control',expected_bytes=16*1024**2)
        response=dict(request,status='PASS',victim_pid=2,observer_pid=1,held=True)
        def save(path,value):saved[Path(path).name]=copy.deepcopy(value)
        def sample(phase):
            nonlocal active
            active+=1;log.append(('preflight_start',threading.get_ident()))
            try:
                time.sleep(.005)
                if mode=='preflight_failure':raise RuntimeError('simulated resource floor')
                now=time.monotonic_ns()-(4_000_000_000 if mode=='stale' else 0)
                return dict(phase=phase,windows=dict(start_monotonic_ns=now,response_received_monotonic_ns=now),
                    resources=dict(gpu_free_bytes=8*1024**3,monitor=dict(ram_query_start_ns=now,memory_query_start_ns=now)))
            finally:active-=1;log.append(('preflight_end',threading.get_ident()))
        def run(*args,**kwargs):
            assert active==0,'CLI overlaps resource preflight'
            log.append(('cli',threading.get_ident()));time.sleep(.005)
            return SimpleNamespace(returncode=0,stdout=json.dumps(response).encode(),stderr=b'')
        def wait_for(predicate,*args):
            while not predicate():
                assert active==0,'Main sampling overlaps the single NVML channel'
                log.append(('main_sample',threading.get_ident()));time.sleep(.001)
        def publish():
            while time.monotonic_ns()<scheduled:time.sleep(.001)
            (root/'evict-trigger.json').write_text('{}')
        publisher=threading.Thread(target=publish);publisher.start()
        namespace=dict(time=time,threading=threading,traceback=traceback,json=json,
            TIMING_POLICY=dict(preflight_lead_ns=350_000_000,resource_max_age_ns=3_000_000_000),
            h=SimpleNamespace(MIB=1024**2,ROOT=root,REPO=root,NIXIE='fake-only',ENV={},save_json=save),
            sample=sample,wait_for=wait_for,children={'A':SimpleNamespace(poll=lambda:None)},ready={'A':{'pid':1},'B':{'pid':2}},
            subprocess=SimpleNamespace(run=run,TimeoutExpired=subprocess.TimeoutExpired,PIPE=subprocess.PIPE))
        exec(definition,namespace)
        error=None
        try:namespace['make']()(folder,'evict',request,scheduled)
        except RuntimeError as exc:error=str(exc)
        finally:publisher.join()
        if mode=='success':
            assert error is None,error
            command=saved['evict.command.json'];timing=saved['evict.timing.json']
            assert command['exit_code']==0 and command['start_ns']>=scheduled
            assert timing['preflight_end_ns']<=scheduled-150_000_000
            assert timing['fast_poll_begin_ns']<=scheduled-150_000_000
            assert all(0<=age<=3_000_000_000 for age in command['resource_age_ns_at_command'].values())
            assert sum(name=='cli' for name,_ in log)==1
        else:
            assert error and not any(name=='cli' for name,_ in log)
            assert saved['evict.timing.json']['preflight_end_ns'] is not None
        return dict(case=mode,status='PASS',CLI_count=sum(name=='cli' for name,_ in log))


if __name__=='__main__':
    print(json.dumps([exercise(mode) for mode in ['success','preflight_failure','stale']]))
