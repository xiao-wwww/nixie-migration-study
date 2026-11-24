"""One isolated CUPTI13.3 cohort; never starts/stops/reconfigures a daemon."""
import argparse,hashlib,json,os,signal,shutil,subprocess,sys,time
from pathlib import Path
from analyze_cupti_overlap import analyze

PYTHON='/home/biubiu/nixie-test-venv/bin/python'
NIXIE='/home/biubiu/Nixie/target/release/nixie'
DEFAULT_CUPTI=Path('/home/biubiu/nixie-experiments/wsl-completion-20261024/tools/cupti/cuda-cupti-13-3')

def run(a):
    folder=a.run_dir;folder.mkdir(parents=True,exist_ok=False)
    snap=folder/'scripts-snapshot';snap.mkdir()
    for name in ['run_cupti_overlap.py','analyze_cupti_overlap.py','cupti_activity_probe.py','overlap_probe.py','overlap_analyze.py']:
        shutil.copy2(Path(__file__).with_name(name),snap/name)
    env=os.environ.copy();env.pop('LD_PRELOAD',None);env['LD_LIBRARY_PATH']='/usr/lib/wsl/lib'
    if a.backend=='native':
        for key in list(env):
            if key.startswith('NIXIE_'):env.pop(key)
    meta=dict(backend=a.backend,mode=a.mode,rounds=a.rounds,timestamp_ns=time.time_ns(),
        cupti_root=str(a.cupti_root),commands=[],exit_codes={},
        source_snapshot_sha256={p.name:hashlib.sha256(p.read_bytes()).hexdigest() for p in snap.iterdir()},
        env={k:v for k,v in env.items() if k.startswith(('NIXIE_','CUDA_')) or k=='LD_LIBRARY_PATH'},
        binaries={str(p):hashlib.sha256(p.read_bytes()).hexdigest() for p in [Path(NIXIE),Path(NIXIE).with_name('libnixiesidecar.so')]})
    processes=[];logs=[];workers=[]
    try:
        if a.backend=='nixie':
            for label,args in [('config-before',['config','show']),('status-before',['status','process','--json'])]:
                r=subprocess.run([NIXIE]+args,env=env,stdout=subprocess.PIPE,stderr=subprocess.STDOUT,text=True,timeout=10)
                (folder/(label+'.log')).write_text(r.stdout)
                if r.returncode:raise RuntimeError(f'{label}: {r.returncode}')
        for task in range(1,3 if a.mode=='two-process' else 2):
            work=folder/f'task{task}';workers.append(work)
            cmd=[PYTHON,'-u',str(snap/'cupti_activity_probe.py'),'--run-dir',str(work),'--cupti-root',str(a.cupti_root),
                '--backend',a.backend,'--mode','single' if a.mode=='two-process' else a.mode,'--task',str(task),
                '--rounds',str(a.rounds),'--go-file',str(folder/'go.json')]
            if a.backend=='nixie':cmd=[NIXIE,'run']+cmd
            meta['commands'].append(cmd);log=(folder/f'task{task}.log').open('w');logs.append(log)
            processes.append(subprocess.Popen(cmd,env=env,stdout=log,stderr=subprocess.STDOUT,start_new_session=True))
        deadline=time.monotonic()+60
        while not all((w/'workload/ready.json').exists() for w in workers):
            if any(p.poll() is not None for p in processes):raise RuntimeError('Collector exited before workload READY')
            if time.monotonic()>deadline:raise TimeoutError('Collector READY deadline')
            time.sleep(.03)
        if a.backend=='nixie':
            r=subprocess.run([NIXIE,'status','process','--json'],env=env,stdout=subprocess.PIPE,stderr=subprocess.STDOUT,text=True,timeout=10)
            (folder/'registered-ready.log').write_text(r.stdout)
        (folder/'go.json').write_text(json.dumps(dict(start_monotonic_ns=time.monotonic_ns()+500000000)))
        deadline=time.monotonic()+45
        while any(p.poll() is None for p in processes):
            if time.monotonic()>deadline:raise TimeoutError('Collector workload deadline')
            time.sleep(.03)
    except BaseException as exc:
        meta['launcher_error']=repr(exc)
        for p in processes:
            if p.poll() is None:os.killpg(p.pid,signal.SIGTERM)
        for p in processes:
            try:p.wait(timeout=3)
            except subprocess.TimeoutExpired:os.killpg(p.pid,signal.SIGKILL);p.wait()
    finally:
        for log in logs:log.close()
        meta['exit_codes']={str(i+1):p.poll() for i,p in enumerate(processes)}
        meta['end_timestamp_ns']=time.time_ns();(folder/'metadata.json').write_text(json.dumps(meta,indent=2)+'\n')
    result=analyze(folder);print(json.dumps({k:v for k,v in result.items() if k not in ['kernels','per_process']}),flush=True)
    return 0 if result['data_status']=='VALID_CUPTI_ACTIVITY_AND_DEVICE_SAMPLES' else 1

if __name__=='__main__':
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('--run-dir',type=Path,required=True)
    p.add_argument('--backend',choices=['native','nixie'],required=True)
    p.add_argument('--mode',choices=['single-stream-pair','dual-stream','two-process'],required=True)
    p.add_argument('--rounds',type=int,default=8);p.add_argument('--cupti-root',type=Path,default=DEFAULT_CUPTI)
    sys.exit(run(p.parse_args()))
