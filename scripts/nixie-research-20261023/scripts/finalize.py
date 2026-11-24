"""Check diagnostic guards, restore the known default, and package evidence."""
from launcher import *
from diagnostic_migration import wait_markers, snapshot, gpu_bytes, control


def guard_actions(folder,processes,result):
    wait_markers(folder,(1,),processes)
    time.sleep(.3)
    before=snapshot(folder,'guard-before')
    pid=json.loads((folder/'ready1.json').read_text())['pid']
    initial=gpu_bytes(next(p for p in before if p['pid']==pid))
    for label,destination,size in [('zero','shm','0'),('too-large','shm','512m'),
                                    ('wrong-destination','hostmem','32m')]:
        control(folder,'guard-'+label,pid,'gpu',destination,size)
        after=snapshot(folder,'guard-'+label)
        if gpu_bytes(next(p for p in after if p['pid']==pid))!=initial:
            raise RuntimeError('Rejected diagnostic guard unexpectedly changed residency')
    result['guard_test']=dict(requests=['zero','too-large','wrong-destination'],
                              gpu_residency_unchanged=True)
    (folder/'release').touch()


folder,result=run_case('diagnostic-bounds-rejections',mode='allocation',wss=128,
       seconds=1,hold=0,hold_until_release=True,actions=guard_actions)
trace=(folder/'daemon.trace.log').read_text()
warnings=(folder/'daemon.stdout.log').read_text()
verified='Prefetch request rejected' in warnings and 'NIXIE_EVENT ' not in trace
result['guard_test']['rejection_log_present']=verified
if not verified:
    result['status']='FAIL';result['errors'].append('Negative guard evidence missing')
save_json(folder/'results.json',result);mirror(folder)
if result['status']!='PASS':raise RuntimeError('Diagnostic bounds guard failed')

final_config=start_daemon()  # 128m / 256m / g:0.5 / false; both opt-in flags OFF.
folder,result=run_case('final-default-dual-smoke',tasks=(1,2),seconds=3,hold=1)
if result['status']!='PASS':raise RuntimeError('Final default smoke failed')

closing=ROOT/'env'/'final'
closing.mkdir(parents=True,exist_ok=True)
for label,argv in [('git-status',['git','status','--short']),
        ('git-diff',['git','diff','--no-ext-diff','HEAD']),
        ('git-diff-check',['git','diff','--check']),('status',[NIXIE,'status','-v']),
        ('processes',[NIXIE,'status','process','--json']),('config',[NIXIE,'config','show']),
        ('gpu',['/usr/lib/wsl/lib/nvidia-smi']),('memory',['free','-h']),
        ('daemon-fds',['ls','-l',f'/proc/{final_config["daemon_pid"]}/fd'])]:
    command(closing,label,argv)
check_shm(final_config['daemon_pid'])
save_json(closing/'final-state.json',dict(daemon=final_config,
          physical_resources=resources(),registered_processes=json.loads((closing/'processes.log').read_text()),
          shared_memory_bytes=Path('/dev/shm/nixie_shm_buffer').stat().st_size))

for path in sorted((ROOT/'runs').iterdir()):
    if (path/'metadata.json').exists():
        command(path,'parser-final',[sys.executable,str(SCRIPTS/'parser.py'),'--run-dir',str(path)])

if SCRIPTS.resolve()!=(ROOT/'scripts').resolve():
    shutil.copytree(SCRIPTS,ROOT/'scripts',dirs_exist_ok=True,ignore=shutil.ignore_patterns('__pycache__'))
if MIRROR.resolve()!=ROOT.resolve():
    shutil.copytree(MIRROR/'reports',ROOT/'reports',dirs_exist_ok=True)
    shutil.copytree(MIRROR/'tests',ROOT/'tests',dirs_exist_ok=True)
command(ROOT/'reports','analysis-command',[sys.executable,str(SCRIPTS/'analyze.py'),'--root',str(ROOT)])

# Mirror the complete WSL evidence tree, including every failed attempt.
for name in ('runs','env','daemons','builds','tests','reports'):
    if (ROOT/name).exists() and MIRROR.resolve()!=ROOT.resolve():
        shutil.copytree(ROOT/name,MIRROR/name,dirs_exist_ok=True)
for name in ('current-daemon.json','build-manifest.json','pilot-matrix-results.json'):
    if (ROOT/name).exists() and MIRROR.resolve()!=ROOT.resolve():shutil.copy2(ROOT/name,MIRROR/name)
print('FINALIZED='+str(ROOT),flush=True)
