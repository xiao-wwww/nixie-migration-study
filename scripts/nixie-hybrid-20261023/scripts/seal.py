"""Snapshot source, state and all evidence, then verify the archive independently."""
import hashlib,json,shutil,subprocess,zipfile
from pathlib import Path
import launcher as h

h.ROOT.mkdir(parents=True,exist_ok=True)
folder=h.ROOT/'source-final';folder.mkdir(exist_ok=False)
tracked=subprocess.check_output(['git','diff','--name-only','HEAD'],cwd=h.REPO,text=True).splitlines()
new=subprocess.check_output(['git','ls-files','--others','--exclude-standard'],cwd=h.REPO,text=True).splitlines()
assert all(name.startswith('src/') and name.endswith('.rs') for name in new),new
patch=subprocess.check_output(['git','diff','--no-ext-diff','--binary','HEAD'],cwd=h.REPO)
for name in new:
    p=subprocess.run(['git','diff','--no-index','--src-prefix=a/','--dst-prefix=b/','/dev/null',name],cwd=h.REPO,stdout=subprocess.PIPE,stderr=subprocess.PIPE)
    assert p.returncode==1,(name,p.stderr)
    patch+=p.stdout
(folder/'changes.patch').write_bytes(patch)
files={}
for name in sorted(set(tracked+new)):
    p=h.REPO/name;target=folder/'files'/name;target.parent.mkdir(parents=True,exist_ok=True);target.write_bytes(p.read_bytes())
    files[name]=hashlib.sha256(p.read_bytes()).hexdigest()
h.command(folder,'git-head',['git','rev-parse','HEAD'])
h.command(folder,'git-status',['git','status','--short'])
h.command(folder,'git-diff-check',['git','diff','--check'])
h.command(folder,'patch-reverse-check',['git','apply','--reverse','--check',str(folder/'changes.patch')])
build=json.loads((h.ROOT/'build-manifest.json').read_text())
assert hashlib.sha256(subprocess.check_output(['git','diff','--no-ext-diff','HEAD'],cwd=h.REPO)).hexdigest()==build['source_diff_sha256']
for name,digest in build['untracked_source_sha256'].items():assert files[name]==digest
h.save_json(folder/'source-manifest.json',dict(files=files,binary_sha256=build['binary_sha256'],build_source_diff_sha256=build['source_diff_sha256']))
h.mirror(folder)
state=h.ROOT/'final-state';state.mkdir(exist_ok=False)
pids=h.daemons();assert len(pids)==1,pids
pid=pids[0];h.check_shm(pid)
_,processes=h.command(state,'processes',[h.NIXIE,'status','process','--json']);assert json.loads(processes)==[]
h.command(state,'status',[h.NIXIE,'status','-v'])
h.command(state,'gpu',['/usr/lib/wsl/lib/nvidia-smi'])
allowed=('NIXIE_HYBRID_MAX_ACTIVE','NIXIE_HYBRID_TEST_FAIL_SYNC','NIXIE_RESIDENCY_BUDGET_MIB','NIXIE_RESEARCH_SCHEDULER','NIXIE_DIAGNOSTIC_EVICTION','NIXIE_EVENT_TRACE','LD_LIBRARY_PATH')
raw=dict(entry.split(b'=',1) for entry in (Path('/proc')/str(pid)/'environ').read_bytes().split(b'\0') if b'=' in entry)
selected={key:raw.get(key.encode(),b'').decode() or None for key in allowed}
assert all(not selected[key] for key in allowed if key!='LD_LIBRARY_PATH'),selected
assert selected['LD_LIBRARY_PATH']=='/usr/lib/wsl/lib'
exe_hash=hashlib.sha256((Path('/proc')/str(pid)/'exe').read_bytes()).hexdigest();assert exe_hash==build['binary_sha256']['nixie']
h.save_json(state/'verified-state.json',dict(timestamp_ns=h.time.time_ns(),monotonic_ns=h.time.monotonic_ns(),daemon_pid=pid,daemon_exe_sha256=exe_hash,experiment_environment=selected,registered_processes=[],shared_memory_name_valid=True,resources=h.resources()))
h.mirror(state)
# Collect final daemon traces. These are complete logs, in addition to per-case slices.
for d in (h.ROOT/'daemons').iterdir():
    c=d/'config.json'
    if c.exists():
        trace=Path(json.loads(c.read_text())['trace_path'])
        if trace.exists():shutil.copy2(trace,d/'daemon-final.trace.log')
shutil.copytree(h.SCRIPTS,h.ROOT/'scripts',dirs_exist_ok=True,ignore=shutil.ignore_patterns('__pycache__'))
for name in ('README.md','HARNESS.md','sidecar-quiescence-design.md','cublas-symbol-audit.txt'):
    if (h.MIRROR/name).exists():shutil.copy2(h.MIRROR/name,h.ROOT/name)
shutil.copytree(h.MIRROR/'review',h.ROOT/'review',dirs_exist_ok=True)
shutil.copy2(h.ROOT/'build-manifest.json',h.MIRROR/'build-manifest.json')
shutil.copy2(h.ROOT/'current-daemon.json',h.MIRROR/'current-daemon.json')
stage=h.ROOT.parent/(h.ROOT.name+'-sealed')
assert not stage.exists(),'Do not replace sealed staging evidence'
shutil.copytree(h.ROOT,stage)
manifest={str(p.relative_to(stage)):dict(bytes=p.stat().st_size,sha256=hashlib.sha256(p.read_bytes()).hexdigest()) for p in sorted(stage.rglob('*')) if p.is_file() and p.name!='MANIFEST.json'}
h.save_json(stage/'MANIFEST.json',manifest);shutil.copy2(stage/'MANIFEST.json',h.ROOT/'MANIFEST.json');shutil.copy2(stage/'MANIFEST.json',h.MIRROR/'MANIFEST.json')
archive=h.ROOT.parent/'nixie-hybrid-20261023-evidence.zip'
assert not archive.exists(),'Do not overwrite a sealed archive'
with zipfile.ZipFile(archive,'w',compression=zipfile.ZIP_DEFLATED,compresslevel=6) as z:
    for p in sorted(stage.rglob('*')):
        if p.is_file():z.write(p,h.ROOT.name+'/'+str(p.relative_to(stage)))
with zipfile.ZipFile(archive) as z:
    assert z.testzip() is None
    stored=json.loads(z.read(h.ROOT.name+'/MANIFEST.json'))
    for name,record in stored.items():
        payload=z.read(h.ROOT.name+'/'+name)
        assert len(payload)==record['bytes'] and hashlib.sha256(payload).hexdigest()==record['sha256'],name
checksum=hashlib.sha256(archive.read_bytes()).hexdigest()
target=h.MIRROR.parent/archive.name;shutil.copy2(archive,target)
assert hashlib.sha256(target.read_bytes()).hexdigest()==checksum
record=dict(archive=str(target),bytes=target.stat().st_size,sha256=checksum,verified_manifest_files=len(manifest),zip_crc='PASS',every_manifest_hash='PASS',copied_windows_hash='PASS')
h.save_json(h.MIRROR.parent/'nixie-hybrid-20261023-seal.json',record)
print(json.dumps(record),flush=True)
