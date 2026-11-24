"""Verify explicit API rejections and injected/negotiation failures without GPU pressure."""
import json
import os
from pathlib import Path
import shutil
import signal
import subprocess
import time
from run_hybrid import start,h

def launch(name,script,env,expected_block=False):
    folder=h.ROOT/'negative-gates'/(h.stamp()+'-'+name);folder.mkdir(parents=True)
    config=json.loads((h.ROOT/'current-daemon.json').read_text())
    trace=Path(config['trace_path']);offset=trace.stat().st_size
    h.save_json(folder/'metadata.json',dict(name=name,daemon=config,expected='BLOCKED_FAILCLOSED' if expected_block else 'EXPLICIT_801_REJECTIONS',
        injected_fault=name=='injected-sync-failure',data_status='FAULT_INJECTION_TEST' if name=='injected-sync-failure' else 'REJECTION_TEST'))
    argv=[h.NIXIE,'run',h.PYTHON,'-u',str(script)]
    with (folder/'task.log').open('w') as log:
        process=subprocess.Popen(argv,cwd=h.REPO,env=env,stdout=log,stderr=subprocess.STDOUT,start_new_session=True)
        try:code=process.wait(timeout=6 if expected_block else 25)
        except subprocess.TimeoutExpired:
            os.killpg(process.pid,signal.SIGTERM)
            try:code=process.wait(timeout=8)
            except subprocess.TimeoutExpired:
                os.killpg(process.pid,signal.SIGKILL);code=process.wait(timeout=5)
    time.sleep(.2)
    (folder/'daemon.trace.log').write_bytes(trace.read_bytes()[offset:])
    events=[]
    for line in (folder/'daemon.trace.log').read_text().splitlines():
        if 'NIXIE_EVENT ' in line:events.append(json.loads(line.split('NIXIE_EVENT ',1)[1]))
    if expected_block:
        assert code!=0,'A failed synchronization/protocol check unexpectedly enabled workload'
        text=(folder/'daemon.trace.log').read_text()
        reason='INJECTED_TEST' if name=='injected-sync-failure' else 'capability/synchronization acknowledgement mismatch'
        assert reason in text,(name,text[-3000:])
        assert not any(e.get('event_type') in ('migration_start','migration_end') for e in events),'Migration occurred after failed gate'
        assert not any(e.get('event_type')=='hybrid_active_set' and e.get('reason')=='enable' for e in events),'Enable occurred despite failed initial gate'
        if name=='injected-sync-failure':
            records=[]
            for line in (folder/'task.log').read_text().splitlines():
                if line.startswith('{'):
                    try:records.append(json.loads(line))
                    except ValueError:pass
            assert any(e.get('event_type')=='quiesce_end' and e.get('sync_success') is False for e in records)
    else:
        assert code==0,(code,(folder/'task.log').read_text()[-4000:])
        assert '"success": true' in (folder/'task.log').read_text()
    cleanup_deadline=time.monotonic()+5
    attempt=0
    while True:
        attempt+=1
        _,remaining=h.command(folder,f'processes-after-{attempt}',[h.NIXIE,'status','process','--json'])
        if json.loads(remaining)==[]:break
        assert time.monotonic()<cleanup_deadline,'Registration cleanup did not finish within 5 seconds'
        time.sleep(.1)
    result=dict(status='PASS_EXPECTED_REJECTION',exit_code=code,expected_block=expected_block,
        migration_operations=sum(e.get('event_type')=='migration_start' for e in events),
        physical_driver_failure_measured=False)
    h.save_json(folder/'results.json',result);h.mirror(folder)
    print('NEGATIVE_GATE_PASS='+json.dumps(dict(name=name,path=str(folder),**result)),flush=True)

if __name__=='__main__':
    h.ENV.pop('NIXIE_HYBRID_TEST_FAIL_SYNC',None)
    start(512,True)
    env=h.ENV.copy();env['NIXIE_EVENT_TRACE']='1'
    launch('unsupported-and-second-thread',h.SCRIPTS/'negative_api_workload.py',env)
    probe=h.ROOT/'negative-gates/block_probe.py'
    probe.parent.mkdir(exist_ok=True)
    probe.write_text('import torch\nx=torch.ones(1024*1024,device="cuda")\ntorch.cuda.synchronize()\nprint("UNEXPECTED_PROBE_COMPLETED",flush=True)\n')
    h.ENV['NIXIE_HYBRID_TEST_FAIL_SYNC']='1'
    start(512,True)
    env=h.ENV.copy();env['NIXIE_EVENT_TRACE']='1'
    launch('injected-sync-failure',probe,env,True)
    h.ENV.pop('NIXIE_HYBRID_TEST_FAIL_SYNC',None)
    start(512,True)
    env=h.ENV.copy();env['NIXIE_EVENT_TRACE']='1';env.pop('NIXIE_HYBRID_MAX_ACTIVE',None)
    launch('missing-sidecar-capability',probe,env,True)
    start(None,False,False)
    print('NEGATIVE_GATES_COMPLETE',flush=True)
