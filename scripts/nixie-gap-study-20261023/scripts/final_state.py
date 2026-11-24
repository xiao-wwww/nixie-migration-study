"""Read-only final state and source identity; no daemon restart or source edit."""
from pathlib import Path
import hashlib,json,os,shutil,subprocess,time
import launcher as h
OUT=h.ROOT/'final-state';OUT.mkdir(exist_ok=True);SOURCE=h.ROOT/'source-final';SOURCE.mkdir(exist_ok=True)
def sha(data):return hashlib.sha256(data).hexdigest()
def run(name,args):
    r=subprocess.run(args,cwd=h.REPO,env=h.ENV,capture_output=True,timeout=30)
    (OUT/(name+'.log')).write_bytes(r.stdout+r.stderr)
    return dict(exit_code=r.returncode,stdout=r.stdout.decode(errors='replace'))
head=run('git-head',['git','rev-parse','HEAD']);status=run('git-status',['git','status','--short'])
diff=subprocess.run(['git','diff','--binary','HEAD'],cwd=h.REPO,capture_output=True,check=True).stdout
(SOURCE/'git-diff.patch').write_bytes(diff)
paths=subprocess.run(['git','diff','--name-only','HEAD'],cwd=h.REPO,capture_output=True,text=True,check=True).stdout.splitlines()
extra=subprocess.run(['git','ls-files','--others','--exclude-standard'],cwd=h.REPO,capture_output=True,text=True,check=True).stdout.splitlines()
files={}
for rel in paths+extra:
    p=h.REPO/rel
    if p.is_file() and rel.startswith('src/'):
        out=SOURCE/'files'/rel;out.parent.mkdir(parents=True,exist_ok=True);shutil.copy2(p,out);files[rel]=sha(p.read_bytes())
baseline=json.loads((h.ROOT/'build-manifest.json').read_text())
binary={p.name:sha(p.read_bytes()) for p in (Path(h.NIXIE),h.REPO/'target/release/libnixiesidecar.so')}
pids=h.daemons();daemons=[]
for pid in pids:
    h.check_shm(pid)
    env=dict(x.split(b'=',1) for x in (Path('/proc')/str(pid)/'environ').read_bytes().split(b'\0') if b'=' in x)
    flags={k:env.get(k.encode(),b'').decode() or None for k in ('NIXIE_HYBRID_MAX_ACTIVE','NIXIE_RESIDENCY_BUDGET_MIB','NIXIE_RESEARCH_SCHEDULER','NIXIE_EVENT_TRACE','NIXIE_DIAGNOSTIC_EVICTION','LD_LIBRARY_PATH')}
    daemons.append(dict(pid=pid,argv=(Path('/proc')/str(pid)/'cmdline').read_bytes().decode().split('\0'),environment=flags,shared_memory_live=True))
process=run('nixie-processes',[h.NIXIE,'status','process','--json']);display=run('nixie-status',[h.NIXIE,'status'])
gpu=run('gpu',['nvidia-smi','--query-gpu=uuid,name,driver_version,memory.total,memory.used,memory.free','--format=csv'])
recommended=run('upstream-recommended-object',['git','cat-file','-t','b7466db682cecc0b8a566e814701191d466a0a93'])
matches=binary==baseline['binary_sha256'];diff_matches=sha(diff)==baseline['source_diff_sha256']
untracked_matches=all(files.get(k)==v for k,v in baseline['untracked_source_sha256'].items())
clients=json.loads(process['stdout'])
assert len(daemons)==1 and clients==[] and matches and diff_matches and untracked_matches
assert all(not d['environment'][k] for d in daemons for k in ('NIXIE_HYBRID_MAX_ACTIVE','NIXIE_RESIDENCY_BUDGET_MIB','NIXIE_RESEARCH_SCHEDULER','NIXIE_DIAGNOSTIC_EVICTION'))
record=dict(timestamp_ns=time.time_ns(),timezone='Asia/Shanghai',status='PASS',head=head['stdout'].strip(),git_status=status['stdout'],
    source_files_sha256=files,source_diff_sha256=sha(diff),binary_sha256=binary,source_matches_v3=diff_matches and untracked_matches,
    binaries_match_v3=matches,daemons=daemons,registered_clients=clients,gpu=gpu,upstream_recommended_object=recommended,
    scope='All current experiments finished; existing patched source unchanged. One ordinary daemon kept live with opt-in research flags off.')
h.save_json(OUT/'state.json',record);h.save_json(SOURCE/'source-manifest.json',{k:v for k,v in record.items() if k not in ('daemons','gpu','registered_clients')})
shutil.copy2(h.ROOT/'build-manifest.json',SOURCE/'build-manifest.json')
for folder in (OUT,SOURCE):h.mirror(folder)
print(json.dumps({k:record[k] for k in ('status','source_matches_v3','binaries_match_v3','registered_clients','daemons')},indent=2))
