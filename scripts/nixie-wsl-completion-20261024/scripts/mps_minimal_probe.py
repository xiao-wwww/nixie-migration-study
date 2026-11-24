"""Root-orchestrator entry: isolate an MPS capability test without system edits.

Uses only already downloaded official MPS user binaries and existing WSL
libcuda. Never changes compute mode. All started processes belong to one owned
session; pre-existing MPS activity causes a refusal before any start.
"""
import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import signal
import subprocess
import time
import traceback

TOOLS=Path('/home/biubiu/nixie-experiments/wsl-completion-20261024/tools/mps')
PYTHON='/home/biubiu/nixie-test-venv/bin/python'


def mps_processes():
    output=[]
    for directory in Path('/proc').iterdir():
        if not directory.name.isdigit():continue
        try:
            argv=(directory/'cmdline').read_bytes().split(b'\0')
            executable=os.fsdecode(argv[0])
            if Path(executable).name.startswith('nvidia-cuda-mps'):
                output.append(dict(pid=int(directory.name),uid=directory.stat().st_uid,argv=[os.fsdecode(x) for x in argv if x]))
        except (OSError,ValueError):pass
    return output


def run(folder):
    folder=folder.resolve();folder.mkdir(parents=True,exist_ok=False)
    root=Path('/home/biubiu/nixie-experiments/wsl-completion-20261024').resolve()
    if not folder.is_relative_to(root):raise RuntimeError('Run directory must stay in canonical experiment root')
    existing=mps_processes()
    if existing:raise RuntimeError(f'Existing MPS activity found; will not touch it: {existing}')
    preparation=json.loads((TOOLS/'preparation.json').read_text())
    control=TOOLS/'bin/nvidia-cuda-mps-control';server=TOOLS/'bin/nvidia-cuda-mps-server'
    for item in preparation['extracted']:
        if Path(item['path']) in (control,server):
            assert hashlib.sha256(Path(item['path']).read_bytes()).hexdigest()==item['sha256']
    pipe=folder/'pipe';logs=folder/'mps-logs';pipe.mkdir(mode=0o700);logs.mkdir(mode=0o700)
    env=os.environ.copy()
    for key in list(env):
        if key.startswith('NIXIE_') or key in ('LD_PRELOAD','CUDA_MPS_PIPE_DIRECTORY','CUDA_MPS_LOG_DIRECTORY'):
            env.pop(key)
    env.update(CUDA_MPS_PIPE_DIRECTORY=str(pipe),CUDA_MPS_LOG_DIRECTORY=str(logs),
        CUDA_VISIBLE_DEVICES='0',LD_LIBRARY_PATH='/usr/lib/wsl/lib',
        PATH=str(TOOLS/'bin')+':'+env.get('PATH',''),LD_DEBUG='libs')
    record=dict(status='STARTING',timestamp_ns=time.time_ns(),uid=os.getuid(),preparation=preparation,
        environment={k:env[k] for k in ('CUDA_MPS_PIPE_DIRECTORY','CUDA_MPS_LOG_DIRECTORY','CUDA_VISIBLE_DEVICES','LD_LIBRARY_PATH','PATH','LD_DEBUG')},
        preexisting_mps=existing,commands=[],worker_exit_codes={})
    def command(name,arguments=None,text=None,timeout=5):
        argv=[str(control)]+(arguments or [])
        started=time.monotonic_ns()
        try:
            result=subprocess.run(argv,input=text,stdout=subprocess.PIPE,stderr=subprocess.STDOUT,
                text=True,env=env,timeout=timeout)
            code=result.returncode;output=result.stdout
        except subprocess.TimeoutExpired as exc:
            code=124;output=exc.stdout or ''
            if isinstance(output,bytes):output=output.decode(errors='replace')
            output+='\nCONTROL_COMMAND_TIMEOUT\n'
        (folder/(name+'.log')).write_text(output)
        record['commands'].append(dict(label=name,argv=argv,stdin=text,exit_code=code,
            start_monotonic_ns=started,end_monotonic_ns=time.monotonic_ns()))
        return code,output
    command('control-help',['--help']);command('control-version',['--version'])
    control_log=(folder/'control-foreground.log').open('w');controller=None;clients=[];handles=[]
    try:
        controller=subprocess.Popen([str(control),'-f'],stdout=control_log,stderr=subprocess.STDOUT,
            env=env,start_new_session=True)
        record['control_pid']=controller.pid
        deadline=time.monotonic()+5
        while not (pipe/'control').exists() and controller.poll() is None and time.monotonic()<deadline:time.sleep(.05)
        record['control_socket_exists']=(pipe/'control').exists()
        if controller.poll() is not None or not record['control_socket_exists']:
            record['status']='FAILED_TO_START_CONTROL';return record
        command('server-list-before',text='get_server_list\n')
        command('start-own-server',text=f'start_server -uid {os.getuid()}\n',timeout=8)
        time.sleep(.4)
        code,output=command('server-list-after-start',text='get_server_list\n')
        servers=[int(x) for x in re.findall(r'^([0-9]+)$',output,re.M)]
        record['server_pids']=servers
        if code or not servers:
            record['status']='FAILED_TO_ESTABLISH_MPS_SERVER';return record
        snapshot=folder/'scripts-snapshot';snapshot.mkdir()
        script=Path(__file__).with_name('overlap_probe.py');shutil.copy2(script,snapshot/script.name)
        record['worker_sha256']=hashlib.sha256((snapshot/script.name).read_bytes()).hexdigest()
        for task in (1,2):
            taskdir=folder/f'task{task}';log=(folder/f'task{task}.log').open('w');handles.append(log)
            argv=[PYTHON,'-u',str(snapshot/script.name),'--run-dir',str(taskdir),'--backend','native',
                '--mode','single','--task',str(task),'--rounds','2','--go-file',str(folder/'go.json')]
            clients.append(subprocess.Popen(argv,stdout=log,stderr=subprocess.STDOUT,env=env,start_new_session=True))
            record['commands'].append(dict(label=f'client{task}',argv=argv,pid=clients[-1].pid))
        deadline=time.monotonic()+35
        while not all((folder/f'task{i}/ready.json').exists() for i in (1,2)):
            if any(p.poll() is not None for p in clients):raise RuntimeError('MPS candidate client exited before READY')
            if time.monotonic()>deadline:raise TimeoutError('MPS client READY timeout')
            time.sleep(.05)
        confirmations=[]
        for pid in servers:
            _,status=command(f'server-{pid}-status',text=f'get_server_status {pid}\n')
            _,listing=command(f'server-{pid}-clients',text=f'get_client_list {pid}\n')
            ids=[int(x) for x in re.findall(r'^([0-9]+)$',listing,re.M)]
            confirmations.append(dict(server_pid=pid,active=bool(re.search(r'^ACTIVE\s*$',status,re.M)),
                reported_client_pids=ids,expected_client_pids=[p.pid for p in clients],
                all_clients_mapped=all(p.pid in ids for p in clients)))
        record['server_client_confirmation']=confirmations
        command('mps-ps-ready',text='ps\n')
        (folder/'go.json').write_text(json.dumps(dict(start_monotonic_ns=time.monotonic_ns()+300000000)))
        for i,p in enumerate(clients,1):record['worker_exit_codes'][str(i)]=p.wait(timeout=15)
        passes=all(json.loads((folder/f'task{i}/result.json').read_text())['status']=='PASS' for i in (1,2))
        confirmed=any(r['active'] and r['all_clients_mapped'] for r in confirmations)
        record['status']='MPS_ACTIVE_CLIENT_MAPPING_AND_CORRECTNESS_PASS' if passes and confirmed and not any(record['worker_exit_codes'].values()) else 'MPS_UNCONFIRMED_OR_WORKLOAD_FAILED'
        record['correctness_pass']=passes;record['mps_confirmed']=confirmed
        return record
    except BaseException as exc:
        record['status']='PROBE_FAILED';record['error']=repr(exc);traceback.print_exc();return record
    finally:
        # Child termination can corrupt an MPS server; these are isolated test
        # clients only, and the whole owned server session is then removed.
        for i,p in enumerate(clients,1):
            if p.poll() is None:
                os.killpg(p.pid,signal.SIGTERM)
                try:p.wait(timeout=2)
                except subprocess.TimeoutExpired:os.killpg(p.pid,signal.SIGKILL);p.wait()
            record['worker_exit_codes'][str(i)]=p.returncode
        for handle in handles:handle.close()
        if controller is not None:
            if controller.poll() is None:command('quit-own-controller',text='quit -t 3\n',timeout=5)
            try:controller.wait(timeout=3)
            except subprocess.TimeoutExpired:
                os.killpg(controller.pid,signal.SIGTERM)
                try:controller.wait(timeout=2)
                except subprocess.TimeoutExpired:os.killpg(controller.pid,signal.SIGKILL);controller.wait()
            record['controller_exit_code']=controller.returncode
        control_log.close()
        record['remaining_mps_processes']=mps_processes();record['end_timestamp_ns']=time.time_ns()
        record['all_owned_mps_stopped']=not record['remaining_mps_processes']
        if not record['all_owned_mps_stopped']:record['status']='CLEANUP_REQUIRES_REVIEW'
        (folder/'result.json').write_text(json.dumps(record,indent=2)+'\n')


if __name__=='__main__':
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('--run-dir',type=Path,required=True)
    result=run(p.parse_args().run_dir);print(json.dumps(result),flush=True)
