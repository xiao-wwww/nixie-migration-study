"""WSL experiment launcher. All subprocess arguments are passed without a shell."""
import argparse
import datetime as dt
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import signal
import subprocess
import sys
import time
import traceback
from zoneinfo import ZoneInfo

REPO = Path('/home/biubiu/Nixie')
PYTHON = '/home/biubiu/nixie-test-venv/bin/python'
NIXIE = str(REPO / 'target/release/nixie')
SCRIPTS = Path(__file__).resolve().parent
ROOT = Path(os.environ.get('NIXIE_EXPERIMENT_ROOT', '/home/biubiu/nixie-experiments/wsl-completion-20261024'))
MIRROR = SCRIPTS.parent
ENV = os.environ.copy()
ENV.pop('LD_PRELOAD', None)
ENV.pop('NIXIE_DIAGNOSTIC_EVICTION', None)
ENV.pop('NIXIE_EVENT_TRACE', None)
ENV.update(LD_LIBRARY_PATH='/usr/lib/wsl/lib', RUST_LOG='nixie=trace', NO_COLOR='1')
MIB = 1024 ** 2


def stamp():
    return dt.datetime.now(ZoneInfo('Asia/Shanghai')).strftime('%Y%m%d-%H%M%S-%f')


def save_json(path, data):
    path.write_text(json.dumps(data, indent=2, ensure_ascii=False))


def command(folder, label, argv, timeout=10, required=True, env=None):
    folder.mkdir(parents=True, exist_ok=True)
    begin = time.monotonic_ns()
    wall = time.time_ns()
    try:
        p = subprocess.run([str(x) for x in argv], cwd=REPO, env=env or ENV,
                           stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                           text=True, timeout=timeout)
        rc, output = p.returncode, p.stdout
    except subprocess.TimeoutExpired as e:
        rc = 124
        output = (e.stdout or b'').decode(errors='replace') if isinstance(e.stdout, bytes) else (e.stdout or '')
        output += '\nCOMMAND_TIMEOUT\n'
    (folder / (label + '.log')).write_text(output)
    record = dict(timestamp_ns=wall, monotonic_ns=begin, duration_ns=time.monotonic_ns()-begin,
                  argv=[str(x) for x in argv], exit_code=rc, output_file=label+'.log')
    with (folder / 'commands.jsonl').open('a') as f:
        f.write(json.dumps(record) + '\n')
    if required and rc:
        raise RuntimeError(f'{label}: exit {rc}: {output[-1800:]}')
    return rc, output


def daemons():
    found = []
    for proc in Path('/proc').iterdir():
        if proc.name.isdigit():
            try:
                argv = (proc/'cmdline').read_bytes().split(b'\0')
                if len(argv)>1 and Path(os.fsdecode(argv[0])).name == 'nixie' and argv[1] == b'daemon':
                    found.append(int(proc.name))
            except (FileNotFoundError, PermissionError, ProcessLookupError):
                pass
    return found


def trace_path(pid):
    for fd in (Path('/proc')/str(pid)/'fd').iterdir():
        try:
            path = Path(os.readlink(fd))
            if path.name.startswith('tmp-nixie-daemon-') and path.is_file():
                return path
        except (OSError, FileNotFoundError):
            pass
    return None


def check_shm(pid):
    path = Path('/dev/shm/nixie_shm_buffer')
    if not path.exists():
        raise RuntimeError('STOP: daemon shared-memory name is missing')
    for fd in (Path('/proc')/str(pid)/'fd').iterdir():
        try:
            link = os.readlink(fd)
            if 'nixie_shm_buffer' in link and '(deleted)' in link:
                raise RuntimeError('STOP: daemon holds deleted shared memory')
        except FileNotFoundError:
            pass


def audit():
    folder = ROOT/'env'/stamp()
    folder.mkdir(parents=True)
    calls = [
        ('uname', ['uname','-a']), ('os-release',['cat','/etc/os-release']),
        ('git-head',['git','rev-parse','HEAD']), ('git-status',['git','status','--short']),
        ('git-diff',['git','diff','--no-ext-diff','HEAD']), ('git-diff-check',['git','diff','--check']),
        ('rustc',['/home/biubiu/.cargo/bin/rustc','--version']),
        ('cargo',['/home/biubiu/.cargo/bin/cargo','--version']),
        ('torch',[PYTHON,'-c','import torch; print(torch.__version__,torch.version.cuda,torch.cuda.is_available())']),
        ('memory',['free','-h']), ('filesystems',['df','-h','/dev/shm','/home/biubiu']),
        ('gpu',['/usr/lib/wsl/lib/nvidia-smi']), ('help',[NIXIE,'--help']),
        ('status',[NIXIE,'status','-v']), ('processes',[NIXIE,'status','process','--json']),
        ('config',[NIXIE,'config','show']),
    ]
    for label, argv in calls:
        command(folder,label,argv,required=False,timeout=15)
    save_json(folder/'audit.json',dict(timestamp_ns=time.time_ns(),monotonic_ns=time.monotonic_ns(),
              daemon_pids=daemons(),binaries={str(p):hashlib.sha256(p.read_bytes()).hexdigest()
              for p in [Path(NIXIE),REPO/'target/release/libnixiesidecar.so']}))
    for pid in daemons():
        command(folder,f'daemon-{pid}-fds',['ls','-l',f'/proc/{pid}/fd'])
        check_shm(pid)
    mirror(folder)
    print('AUDIT='+str(folder),flush=True)
    return folder


def mirror(folder):
    target = MIRROR/folder.relative_to(ROOT)
    if target.resolve()==folder.resolve():
        return
    target.parent.mkdir(parents=True,exist_ok=True)
    shutil.copytree(folder,target,dirs_exist_ok=True)


def start_daemon(shmem='128m', hostmem='256m', budget='g:0.5', diagnostic=False, event_trace=False):
    folder = ROOT/'daemons'/(stamp()+'-'+('diagnostic' if diagnostic else 'baseline'))
    folder.mkdir(parents=True)
    existing = daemons()
    if len(existing)>1:
        raise RuntimeError(f'STOP: multiple daemons {existing}')
    if existing:
        rc, output = command(folder,'previous-processes',[NIXIE,'status','process','--json'])
        if json.loads(output):
            raise RuntimeError('STOP: existing registered processes; daemon left untouched')
        old = existing[0]
        old_trace = trace_path(old)
        if old_trace:
            shutil.copy2(old_trace,folder/'previous-daemon.trace.log')
        os.kill(old,signal.SIGINT)
        deadline=time.monotonic()+15
        while daemons():
            if time.monotonic()>deadline:
                raise RuntimeError('STOP: old daemon has not exited; no second instance started')
            time.sleep(.1)
    argv=[NIXIE,'daemon','--shmem',shmem,'--hostmem',hostmem,
          '--device-limit',budget,'--auto-prefetch','false']
    denv=ENV.copy()
    if diagnostic:
        denv['NIXIE_DIAGNOSTIC_EVICTION']='1'
    if event_trace:
        denv['NIXIE_EVENT_TRACE']='1'
    with (folder/'daemon.stdout.log').open('w') as f:
        p=subprocess.Popen(argv,cwd=REPO,env=denv,stdin=subprocess.DEVNULL,
                           stdout=f,stderr=subprocess.STDOUT,start_new_session=True)
    deadline=time.monotonic()+20
    startup_attempt=0
    while True:
        if p.poll() is not None:
            raise RuntimeError(f'New daemon exited {p.returncode}: {folder}')
        startup_attempt+=1
        rc, output=command(folder,f'startup-status-{startup_attempt}',[NIXIE,'status'],required=False,timeout=2)
        if rc==0 and Path('/dev/shm/nixie_shm_buffer').exists():
            break
        if time.monotonic()>deadline:
            raise RuntimeError('Daemon startup timeout')
        time.sleep(.25)
    check_shm(p.pid)
    config=dict(config_id=folder.name,daemon_pid=p.pid,argv=argv,shmem=shmem,hostmem=hostmem,
                budget=budget,diagnostic_eviction=diagnostic,event_trace=event_trace,
                stdout_path=str(folder/'daemon.stdout.log'),trace_path=str(trace_path(p.pid)),
                timestamp_ns=time.time_ns(),monotonic_ns=time.monotonic_ns())
    save_json(folder/'config.json',config)
    save_json(ROOT/'current-daemon.json',config)
    command(folder,'config',[NIXIE,'config','show'])
    mirror(folder)
    print('DAEMON='+json.dumps(config),flush=True)
    return config


def resources():
    mem={}
    for line in Path('/proc/meminfo').read_text().splitlines():
        key,value=line.split(':',1)
        mem[key]=int(value.strip().split()[0])*1024
    p=subprocess.run(['/usr/lib/wsl/lib/nvidia-smi','--query-gpu=memory.free','--format=csv,noheader,nounits'],
                     env=ENV,text=True,stdout=subprocess.PIPE,stderr=subprocess.STDOUT,timeout=3)
    free_gpu=int(p.stdout.strip().splitlines()[0])*MIB if p.returncode==0 else None
    if mem['MemAvailable']<768*MIB:
        raise RuntimeError('STOP: WSL MemAvailable below 768MiB')
    if free_gpu is not None and free_gpu<1024*MIB:
        raise RuntimeError('STOP: physical GPU free below 1GiB safety margin')
    return dict(mem_available_bytes=mem['MemAvailable'],swap_free_bytes=mem['SwapFree'],gpu_free_bytes=free_gpu)


def run_case(name, backend='nixie', tasks=(1,), mode='correctness', wss=128,
             seconds=5, hold=2, interval=1, sampling=True, pattern='few-large',
             actions=None, hold_until_release=False, poll_ms=20, block_mib=16, task_arguments=None, before_go=None):
    folder=ROOT/'runs'/(stamp()+'-'+name)
    folder.mkdir(parents=True)
    metadata=dict(run_id=folder.name,name=name,data_status='MEASURED',backend=backend,
        task_ids=list(tasks),mode=mode,logical_wss_mib_each=wss if mode in ('allocation','mixed') else 12,
        seconds=seconds,hold=hold,sample_interval=interval,sampling=sampling,seed=1729,
        pattern=pattern,poll_ms=poll_ms,block_mib=block_mib,task_arguments=task_arguments,
        workload_sha256=hashlib.sha256((SCRIPTS/'workload.py').read_bytes()).hexdigest(),
        timestamp_ns=time.time_ns(),monotonic_ns=time.monotonic_ns(),timezone='Asia/Shanghai',
        daemon_timezone_offset='+08:00',daemon_log_date=dt.datetime.now(ZoneInfo('Asia/Shanghai')).date().isoformat(),
        budget_semantics='per-process logical allocation cap, NOT global residency budget')
    if (ROOT/'current-daemon.json').exists():
        metadata['daemon']=json.loads((ROOT/'current-daemon.json').read_text())
    try:
        metadata['resources_before']=resources()
        command(folder,'git-head',['git','rev-parse','HEAD'])
        command(folder,'git-diff',['git','diff','--no-ext-diff','HEAD'])
        metadata['binary_sha256']={p.name:hashlib.sha256(p.read_bytes()).hexdigest()
                                  for p in [Path(NIXIE),REPO/'target/release/libnixiesidecar.so']}
        if (ROOT/'build-manifest.json').exists():
            metadata['build_manifest']=json.loads((ROOT/'build-manifest.json').read_text())
        live=daemons()
        if len(live)!=1:
            raise RuntimeError(f'Exactly one daemon required for experiment sampling, got {live}')
        daemon_pid=live[0]
        check_shm(daemon_pid)
        trace=trace_path(daemon_pid)
        trace_offset=trace.stat().st_size if trace else 0
        stdout=Path(metadata.get('daemon',{}).get('stdout_path','/nonexistent'))
        stdout_offset=stdout.stat().st_size if stdout.exists() else 0
    except BaseException as e:
        save_json(folder/'metadata.json',metadata)
        result=dict(run_id=folder.name,status='FAIL',stage='preflight',exit_codes=[],errors=[str(e)])
        save_json(folder/'results.json',result)
        (folder/'launcher-error.log').write_text(traceback.format_exc())
        mirror(folder)
        print('RUN='+json.dumps(dict(path=str(folder),**result)),flush=True)
        return folder,result
    save_json(folder/'metadata.json',metadata)
    processes=[]
    files=[]
    sampler=None
    result=dict(run_id=folder.name,status='FAIL',exit_codes=[],errors=[])
    started=time.monotonic_ns()
    try:
        if sampling:
            sf=(folder/'sampler.log').open('w');files.append(sf)
            sampler=subprocess.Popen([sys.executable,str(SCRIPTS/'sampler.py'),'--run-dir',str(folder),
                '--nixie',NIXIE,'--interval',str(interval),'--max-seconds','180'],
                env=ENV,stdout=sf,stderr=subprocess.STDOUT,start_new_session=True)
        for task in tasks:
            f=(folder/f'task{task}.log').open('w');files.append(f)
            argv=[PYTHON,'-u',str(SCRIPTS/'workload.py'),'--task',str(task),'--mode',mode,
                  '--wss-mib',str(wss),'--seconds',str(seconds),'--hold',str(hold),
                  '--run-dir',str(folder),'--seed','1729','--pattern',pattern,
                  '--poll-ms',str(poll_ms),'--block-mib',str(block_mib)]
            if hold_until_release:
                argv+=['--hold-until-release']
            argv+=list((task_arguments or {}).get(task,[]))
            if backend=='nixie':
                argv=[NIXIE,'run']+argv
            with (folder/'launch-commands.jsonl').open('a') as log:
                log.write(json.dumps(dict(argv=argv,timestamp_ns=time.time_ns(),monotonic_ns=time.monotonic_ns()))+'\n')
            task_env=ENV.copy()
            if metadata.get('daemon',{}).get('event_trace'):
                task_env['NIXIE_EVENT_TRACE']='1'
            else:
                task_env.pop('NIXIE_EVENT_TRACE',None)
            # Keep the submitting sidecar and daemon on the same opt-in protocol.
            hybrid_limit=metadata.get('daemon',{}).get('hybrid_max_active')
            if hybrid_limit is not None:
                task_env['NIXIE_HYBRID_MAX_ACTIVE']=str(hybrid_limit)
            else:
                task_env.pop('NIXIE_HYBRID_MAX_ACTIVE',None)
            processes.append(subprocess.Popen(argv,cwd=REPO,env=task_env,stdin=subprocess.DEVNULL,
                stdout=f,stderr=subprocess.STDOUT,start_new_session=True))
        deadline=time.monotonic()+60
        while not all((folder/f'ready{t}.json').exists() for t in tasks):
            if any(p.poll() is not None for p in processes):
                raise RuntimeError('Task exited before ready barrier')
            if time.monotonic()>deadline:
                raise TimeoutError('Workload ready timeout')
            time.sleep(.1)
        result['ready']=[json.loads((folder/f'ready{t}.json').read_text()) for t in tasks]
        if before_go:
            before_go(folder,processes,result)
        (folder/'go').write_text(str(time.monotonic_ns()))
        result['go_monotonic_ns']=time.monotonic_ns()
        if actions:
            actions(folder,processes,result)
        deadline=time.monotonic()+seconds+hold+70
        next_resource=0
        while any(p.poll() is None for p in processes):
            if time.monotonic()>deadline:
                raise TimeoutError('Workload completion timeout')
            if time.monotonic()>next_resource:
                resources()
                check_shm(daemon_pid)
                if daemon_pid not in daemons():
                    raise RuntimeError('Daemon exited during workload')
                next_resource=time.monotonic()+3
            time.sleep(.1)
        result['exit_codes']=[p.wait() for p in processes]
        result['task_results']=[json.loads((folder/f'result{t}.json').read_text())
                                if (folder/f'result{t}.json').exists() else None for t in tasks]
        result['status']='PASS' if result['exit_codes']==[0]*len(tasks) and all(result['task_results']) else 'FAIL'
    except BaseException as e:
        result['errors'].append(str(e))
        (folder/'launcher-error.log').write_text(traceback.format_exc())
    finally:
        for p in processes:
            if p.poll() is None:
                os.killpg(p.pid,signal.SIGTERM)
                try:
                    p.wait(timeout=8)
                except subprocess.TimeoutExpired:
                    result['errors'].append(f'Unresponsive task process group {p.pid}; not force-killed')
        result['exit_codes']=[p.poll() for p in processes]
        result['elapsed_ns']=time.monotonic_ns()-started
        (folder/'sampler.stop').touch()
        if sampler:
            try:
                result['sampler_exit_code']=sampler.wait(timeout=12)
            except subprocess.TimeoutExpired:
                os.killpg(sampler.pid,signal.SIGTERM)
                result['sampler_exit_code']=sampler.wait(timeout=5)
        for f in files:
            f.close()
        if trace and trace.exists():
            with trace.open('rb') as f:
                f.seek(trace_offset)
                (folder/'daemon.trace.log').write_bytes(f.read())
        if stdout.exists():
            with stdout.open('rb') as f:
                f.seek(stdout_offset)
                (folder/'daemon.stdout.log').write_bytes(f.read())
        command(folder,'status-after',[NIXIE,'status','-v'],required=False)
        command(folder,'processes-after',[NIXIE,'status','process','--json'],required=False)
        try:
            result['resources_after']=resources()
        except BaseException as e:
            result['resource_snapshot_error']=str(e)
            result['errors'].append(str(e))
            result['status']='FAIL'
        save_json(folder/'results.json',result)
        if (SCRIPTS/'parser.py').exists():
            command(folder,'parser',[sys.executable,str(SCRIPTS/'parser.py'),'--run-dir',str(folder)],required=False)
        mirror(folder)
        print('RUN='+json.dumps(dict(path=str(folder),name=name,status=result['status'],exit_codes=result['exit_codes'],errors=result['errors'])),flush=True)
    return folder,result


def baseline():
    audit()
    start_daemon()
    for name,backend,tasks in [('native-A','native',(1,)),('nixie-A','nixie',(1,)),
            ('nixie-B','nixie',(2,)),('nixie-AB','nixie',(1,2))]:
        _,result=run_case(name,backend,tasks,seconds=6,hold=2)
        if result['status']!='PASS':
            raise RuntimeError(f'Gate 0 failed: {name}')


if __name__=='__main__':
    p=argparse.ArgumentParser()
    sub=p.add_subparsers(dest='action',required=True)
    sub.add_parser('audit');sub.add_parser('baseline')
    d=sub.add_parser('daemon')
    d.add_argument('--shmem',default='128m');d.add_argument('--hostmem',default='256m')
    d.add_argument('--budget',default='g:0.5');d.add_argument('--diagnostic',action='store_true')
    d.add_argument('--event-trace',action='store_true')
    r=sub.add_parser('run')
    r.add_argument('--name',required=True);r.add_argument('--backend',choices=['native','nixie'],default='nixie')
    r.add_argument('--tasks',default='1');r.add_argument('--mode',default='correctness')
    r.add_argument('--wss',type=int,default=128);r.add_argument('--seconds',type=float,default=6)
    r.add_argument('--hold',type=float,default=2);r.add_argument('--interval',type=float,default=1)
    r.add_argument('--pattern',default='few-large');r.add_argument('--no-sampling',action='store_true')
    args=p.parse_args()
    ROOT.mkdir(parents=True,exist_ok=True)
    if args.action=='audit':audit()
    elif args.action=='daemon':start_daemon(args.shmem,args.hostmem,args.budget,args.diagnostic,args.event_trace)
    elif args.action=='baseline':baseline()
    else:
        _,res=run_case(args.name,args.backend,tuple(map(int,args.tasks.split(','))),args.mode,
                       args.wss,args.seconds,args.hold,args.interval,not args.no_sampling,args.pattern)
        raise SystemExit(0 if res['status']=='PASS' else 1)
