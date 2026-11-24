"""Controlled recovery of the recorded idle/hung daemon, then locked build."""
from launcher import *

folder=ROOT/'builds'/stamp()
folder.mkdir(parents=True)
state=json.loads((ROOT/'current-daemon.json').read_text())
pid=state['daemon_pid']
command(folder,'processes-before',['ps','-eo','pid,ppid,stat,args'])
command(folder,'status-before',[NIXIE,'status'],timeout=3,required=False)
command(folder,'memory-before',['free','-h'])
command(folder,'gpu-before',['/usr/lib/wsl/lib/nvidia-smi'])
command(folder,'git-diff-before',['git','diff','--no-ext-diff','HEAD'])
if daemons()!=[pid]:
    raise RuntimeError('Daemon identity changed; recovery cancelled')
clients=[]
for proc in Path('/proc').iterdir():
    if not proc.name.isdigit():continue
    try:
        if 'libnixiesidecar.so' in (proc/'maps').read_text():clients.append(int(proc.name))
    except (PermissionError,FileNotFoundError,ProcessLookupError):pass
save_json(folder/'recovery-check.json',dict(daemon_pid=pid,sidecar_client_pids=clients,
          timestamp_ns=time.time_ns(),monotonic_ns=time.monotonic_ns()))
if clients:raise RuntimeError(f'Registered/sidecar clients remain: {clients}; recovery cancelled')
trace=trace_path(pid)
if trace:shutil.copy2(trace,folder/'hung-daemon.trace.log')
shutil.copy2(state['stdout_path'],folder/'hung-daemon.stdout.log')
command(folder,'daemon-fds',['ls','-l',f'/proc/{pid}/fd'])
os.kill(pid,signal.SIGINT)
deadline=time.monotonic()+15
while daemons():
    if time.monotonic()>deadline:raise RuntimeError('SIGINT did not stop daemon; no force kill used')
    time.sleep(.1)
save_json(folder/'recovery-result.json',dict(graceful_sigint_exit=True,old_daemon_pid=pid))
build_env=ENV.copy()
build_env.update(CUDARC_CUDA_VERSION='12080',RUSTFLAGS='-L native=/usr/lib/wsl/lib')
build_argv=['/home/biubiu/.cargo/bin/cargo','build','--release','--locked','-j','2']
print('BUILD_LOG='+str(folder/'release-build.log'),flush=True)
rc,output=command(folder,'release-build',build_argv,timeout=300,required=False,env=build_env)
manifest=dict(timestamp_ns=time.time_ns(),argv=build_argv,exit_code=rc,
              env={k:build_env[k] for k in ('CUDARC_CUDA_VERSION','RUSTFLAGS','LD_LIBRARY_PATH')},
              source_diff_sha256=hashlib.sha256((folder/'git-diff-before.log').read_bytes()).hexdigest())
if rc==0:
    manifest['binary_sha256']={p.name:hashlib.sha256(p.read_bytes()).hexdigest()
                              for p in (Path(NIXIE),REPO/'target/release/libnixiesidecar.so')}
    save_json(ROOT/'build-manifest.json',manifest)
save_json(folder/'build-manifest.json',manifest)
mirror(folder)
print('BUILD_RESULT='+json.dumps(manifest),flush=True)
if rc:
    print(output[-6000:],flush=True)
    raise SystemExit(rc)
