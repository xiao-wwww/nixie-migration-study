"""Read-only final verification; refuses to label an active experiment clean."""
import hashlib,json,os,shutil,time,subprocess
from pathlib import Path
import launcher as h

if __name__=='__main__':
    folder=h.ROOT/'final-environment'/h.stamp();folder.mkdir(parents=True)
    pids=h.daemons();assert len(pids)==1,pids
    pid=pids[0];h.check_shm(pid)
    _,out=h.command(folder,'processes',[h.NIXIE,'status','process','--json'])
    clients=json.loads(out);assert clients==[],clients
    argv=[os.fsdecode(x) for x in (Path('/proc')/str(pid)/'cmdline').read_bytes().split(b'\0') if x]
    assert argv[0]==h.NIXIE,'Daemon executable does not belong to this repository'
    environment=dict(os.fsdecode(x).split('=',1) for x in (Path('/proc')/str(pid)/'environ').read_bytes().split(b'\0') if b'=' in x)
    keys=['NIXIE_EVENT_TRACE','NIXIE_DIAGNOSTIC_EVICTION','NIXIE_RESIDENCY_BUDGET_MIB',
          'NIXIE_RESEARCH_SCHEDULER','NIXIE_HYBRID_MAX_ACTIVE','NIXIE_RESEARCH_QUANTUM_MS',
          'NIXIE_HOSTMEM_BURST_MIB','NIXIE_HYBRID_TEST_FAIL_SYNC']
    switches={key:environment.get(key) for key in keys}
    assert all(v is None for v in switches.values()),switches
    assert environment.get('LD_LIBRARY_PATH')=='/usr/lib/wsl/lib','Unexpected daemon NVML library path'
    for flag,value in [('--shmem','128m'),('--hostmem','256m'),('--device-limit','g:0.5'),('--auto-prefetch','false')]:
        assert argv[argv.index(flag)+1]==value,argv
    calls=[('status',[h.NIXIE,'status','-v']),('config',[h.NIXIE,'config','show']),
           ('git-head',['git','rev-parse','HEAD']),('git-status',['git','status','--short']),
           ('git-diff',['git','diff','--no-ext-diff','HEAD']),('git-diff-check',['git','diff','--check']),
           ('gpu',['/usr/lib/wsl/lib/nvidia-smi']),('memory',['free','-h'])]
    for label,command in calls:h.command(folder,label,command)
    binaries={p.name:hashlib.sha256(p.read_bytes()).hexdigest() for p in [Path(h.NIXIE),h.REPO/'target/release/libnixiesidecar.so']}
    manifest=json.loads((h.ROOT/'build-manifest.json').read_text())
    assert binaries==manifest['binary_sha256'],'Release binaries changed after tested build'
    running_daemon_sha256=hashlib.sha256((Path('/proc')/str(pid)/'exe').read_bytes()).hexdigest()
    assert running_daemon_sha256==binaries['nixie'],'Running daemon differs from tested release binary'
    source_diff_sha256=hashlib.sha256(subprocess.check_output(['git','diff','--no-ext-diff','HEAD'],cwd=h.REPO)).hexdigest()
    assert source_diff_sha256==manifest['source_diff_sha256'],'Tracked source changed after tested build'
    untracked=subprocess.check_output(['git','ls-files','--others','--exclude-standard'],cwd=h.REPO,text=True).splitlines()
    untracked_source_sha256={name:hashlib.sha256((h.REPO/name).read_bytes()).hexdigest()
        for name in untracked if Path(name).suffix=='.rs'}
    assert untracked_source_sha256==manifest['untracked_source_sha256'],'Untracked Rust source set/content changed after tested build'
    snapshot=h.ROOT/'source-dead-admission-fixed'
    expected_source=json.loads((snapshot/'source-manifest.json').read_text())
    head=subprocess.check_output(['git','rev-parse','HEAD'],cwd=h.REPO,text=True).strip()
    assert head==(snapshot/'git-head.log').read_text().strip(),'Git baseline changed after source snapshot'
    assert json.loads((snapshot/'build-manifest.json').read_text())==manifest,'Snapshot differs from tested build'
    assert expected_source['binary_sha256']==binaries
    for name,expected_hash in expected_source['source_sha256'].items():
        assert hashlib.sha256((h.REPO/name).read_bytes()).hexdigest()==expected_hash,'Source snapshot differs: '+name
    trace=h.trace_path(pid)
    if trace:shutil.copy2(trace,folder/'ordinary-daemon.trace.log')
    state=dict(status='PASS',timestamp_unix_ns=time.time_ns(),daemon_pid=pid,client_count=len(clients),
        argv=argv,experiment_switches=switches,ld_library_path=environment.get('LD_LIBRARY_PATH'),
        shm_named_and_not_deleted=True,resources=h.resources(),binary_sha256=binaries,
        source_diff_sha256=source_diff_sha256,untracked_source_sha256=untracked_source_sha256,
        git_head=head,source_snapshot=str(snapshot),source_snapshot_files_verified=len(expected_source['source_sha256']),
        running_daemon_sha256=running_daemon_sha256,
        final_environment=str(folder),scope='Read-only end-of-experiment snapshot; ordinary daemon intentionally remains running.')
    h.save_json(h.ROOT/'final-state.json',state);h.save_json(h.MIRROR/'final-state.json',state);h.mirror(folder)
    print(json.dumps(state,indent=2),flush=True)
