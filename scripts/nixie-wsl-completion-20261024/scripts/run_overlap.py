"""Run one bounded overlap cohort under the existing daemon configuration.

Never starts/stops/reconfigures a daemon. Only spawned process groups may be
terminated on timeout. Root orchestrator must serialize cohorts and preserve
daemon trace/configuration around a Nixie cohort.
"""
import argparse
import hashlib
import json
import os
from pathlib import Path
import signal
import shutil
import subprocess
import sys
import time

from overlap_analyze import analyze

PYTHON='/home/biubiu/nixie-test-venv/bin/python'
NIXIE='/home/biubiu/Nixie/target/release/nixie'


def run(a):
    folder=a.run_dir;folder.mkdir(parents=True,exist_ok=False)
    source_dir=Path(__file__).parent
    snapshot=folder/'scripts-snapshot';snapshot.mkdir()
    for name in ['overlap_probe.py','overlap_analyze.py','run_overlap.py']:
        shutil.copy2(source_dir/name,snapshot/name)
    script=snapshot/'overlap_probe.py'
    env=os.environ.copy();env.pop('LD_PRELOAD',None)
    env['LD_LIBRARY_PATH']='/usr/lib/wsl/lib'
    if a.backend=='native':
        for key in list(env):
            if key.startswith('NIXIE_'):env.pop(key)
    workers=[];logs=[];processes=[];exitcodes={}
    count=2 if a.mode=='two-process' else 1
    meta=dict(backend=a.backend,mode=a.mode,rounds=a.rounds,timestamp_ns=time.time_ns(),
        worker_sha256=hashlib.sha256(script.read_bytes()).hexdigest(),
        source_snapshot_sha256={p.name:hashlib.sha256(p.read_bytes()).hexdigest() for p in snapshot.iterdir()},
        env={k:v for k,v in env.items() if k.startswith(('NIXIE_','CUDA_')) or k=='LD_LIBRARY_PATH'},
        binaries={str(p):hashlib.sha256(p.read_bytes()).hexdigest() for p in
            [Path(NIXIE),Path(NIXIE).with_name('libnixiesidecar.so')]},commands=[])
    if a.backend=='nixie':
        for name,argv in [('config-before',[NIXIE,'config','show']),('status-before',[NIXIE,'status','process','--json'])]:
            r=subprocess.run(argv,stdout=subprocess.PIPE,stderr=subprocess.STDOUT,text=True,env=env,timeout=10)
            (folder/(name+'.log')).write_text(r.stdout)
            if r.returncode:raise RuntimeError(f'{name}: {r.returncode}')
    try:
        for task in range(1,count+1):
            taskdir=folder/f'task{task}';workers.append(taskdir)
            mode='single' if a.mode=='two-process' else a.mode
            cmd=[PYTHON,'-u',str(script),'--run-dir',str(taskdir),'--backend',a.backend,
                '--mode',mode,'--task',str(task),'--rounds',str(a.rounds),'--go-file',str(folder/'go.json')]
            if a.backend=='nixie':cmd=[NIXIE,'run']+cmd
            meta['commands'].append(cmd);log=(folder/f'task{task}.log').open('w');logs.append(log)
            processes.append(subprocess.Popen(cmd,stdout=log,stderr=subprocess.STDOUT,env=env,start_new_session=True))
        deadline=time.monotonic()+60
        while not all((p/'ready.json').exists() for p in workers):
            if any(p.poll() is not None for p in processes):raise RuntimeError('Worker exited before READY')
            if time.monotonic()>deadline:raise TimeoutError('READY deadline')
            time.sleep(.05)
        if a.backend=='nixie':
            r=subprocess.run([NIXIE,'status','process','--json'],stdout=subprocess.PIPE,stderr=subprocess.STDOUT,
                text=True,env=env,timeout=10);(folder/'registered-ready.log').write_text(r.stdout)
        (folder/'go.json').write_text(json.dumps(dict(start_monotonic_ns=time.monotonic_ns()+500000000)))
        deadline=time.monotonic()+45
        while any(p.poll() is None for p in processes):
            if time.monotonic()>deadline:raise TimeoutError('Workload deadline')
            time.sleep(.02)
        exitcodes={str(i+1):p.returncode for i,p in enumerate(processes)}
    except BaseException as exc:
        meta['launcher_error']=repr(exc)
        for p in processes:
            if p.poll() is None:
                os.killpg(p.pid,signal.SIGTERM)
        for p in processes:
            try:p.wait(timeout=3)
            except subprocess.TimeoutExpired:os.killpg(p.pid,signal.SIGKILL);p.wait()
        exitcodes={str(i+1):p.returncode for i,p in enumerate(processes)}
    finally:
        for log in logs:log.close()
        meta['exit_codes']=exitcodes;meta['end_timestamp_ns']=time.time_ns()
        (folder/'metadata.json').write_text(json.dumps(meta,indent=2)+'\n')
    result=analyze(folder)
    print(json.dumps(result),flush=True)
    if any(exitcodes.values()) or meta.get('launcher_error'):return 1
    return 0


if __name__=='__main__':
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--run-dir',type=Path,required=True)
    p.add_argument('--backend',choices=['native','nixie'],required=True)
    p.add_argument('--mode',choices=['single-stream-pair','dual-stream','two-process'],required=True)
    p.add_argument('--rounds',type=int,default=8)
    sys.exit(run(p.parse_args()))
