"""Freeze this new evidence cohort only; verify every ZIP entry and source identity."""
import hashlib,json,shutil,subprocess,time,zipfile
from pathlib import Path
import launcher as h

def sha(p):
    value=hashlib.sha256()
    with p.open('rb') as f:
        for block in iter(lambda:f.read(1024*1024),b''):value.update(block)
    return value.hexdigest()

root=h.MIRROR
assert (root/'README.md').is_file()
previous=json.loads((root.parent/'nixie-gap-study-20261024-checkpoint2-seal.json').read_text())
assert sha(root.parent/'nixie-gap-study-20261024-checkpoint2-evidence.zip')==previous['sha256']
f=h.ROOT/'final-state';f.mkdir(exist_ok=True)
_,clients=h.command(f,'delivery-processes',[h.NIXIE,'status','process','--json']);assert json.loads(clients)==[]
h.command(f,'delivery-status',[h.NIXIE,'status','-v']);live=h.daemons();assert len(live)==1;h.check_shm(live[0])
config=json.loads((h.ROOT/'current-daemon.json').read_text())
assert config['hybrid_max_active'] is None and config['residency_budget_mib'] is None and not config['event_trace']
build=json.loads((h.ROOT/'build-manifest.json').read_text())
assert hashlib.sha256(subprocess.check_output(['git','diff','--no-ext-diff','HEAD'],cwd=h.REPO)).hexdigest()==build['source_diff_sha256']
for name,expected in build['binary_sha256'].items():assert sha(h.REPO/'target/release'/name)==expected
for name,expected in build['untracked_source_sha256'].items():assert sha(h.REPO/name)==expected
h.save_json(f/'delivery-state.json',dict(status='PASS',registered_clients=[],daemon_pid=live[0],resources=h.resources(),config=config,
    source_and_binary_match_tested_build=True,timestamp_ns=time.time_ns()))
h.mirror(f)
# Include complete stdout/trace for every controlled daemon, including last idle one.
for d in (h.ROOT/'daemons').iterdir():
    c=d/'config.json'
    # Per-run slices already contain exact offset-bounded experiment events.
    # Each stopped instance's full trace was captured in its successor's
    # previous-daemon.trace.log before restart; capture only the live one here.
    if c.exists():
        cfg=json.loads(c.read_text())
        if cfg['daemon_pid']==live[0]:
            trace=Path(cfg['trace_path'])
            if trace.is_file():shutil.copy2(trace,d/'daemon.full.trace.log')
    h.mirror(d)
for p in h.ROOT.iterdir():
    if p.is_file():shutil.copy2(p,root/p.name)
# Scripts, reviews and report are authored in the Windows deliverable directory.
for name in ['scripts','review','reference','README.md']:
    p=root/name;t=h.ROOT/name
    if p.is_dir():shutil.copytree(p,t,dirs_exist_ok=True,ignore=shutil.ignore_patterns('__pycache__'))
    else:shutil.copy2(p,t)
entries=[]
for p in sorted(root.rglob('*')):
    if not p.is_file() or '__pycache__' in p.parts or p.name=='file-manifest.json':continue
    entries.append(dict(path=p.relative_to(root).as_posix(),bytes=p.stat().st_size,sha256=sha(p)))
h.save_json(root/'file-manifest.json',dict(schema='nixie-cublas-v4-seal',timestamp_ns=time.time_ns(),canonical=str(h.ROOT),
    excluded=['__pycache__','file-manifest.json self-reference'],files=entries))
target=root.parent/'nixie-cublas-20261024-evidence.zip';assert not target.exists()
with zipfile.ZipFile(target,'x',compression=zipfile.ZIP_DEFLATED,compresslevel=6) as z:
    for entry in entries:z.write(root/entry['path'],arcname=entry['path'])
    z.write(root/'file-manifest.json',arcname='file-manifest.json')
with zipfile.ZipFile(target) as z:
    assert z.testzip() is None
    for entry in entries:
        check=hashlib.sha256()
        with z.open(entry['path']) as f:
            for block in iter(lambda:f.read(1024*1024),b''):check.update(block)
        assert check.hexdigest()==entry['sha256'],entry['path']
receipt=dict(status='SEALED_VERIFIED',sha256=sha(target),zip_path=str(target),bytes=target.stat().st_size,
    verified_files=len(entries),all_entry_sha256_match=True,zip_crc_checked=True,timestamp_ns=time.time_ns(),
    prior_sealed_artifacts_untouched=True,registered_clients=[],source_and_binary_match_tested_build=True)
h.save_json(root.parent/'nixie-cublas-20261024-seal.json',receipt)
shutil.copy2(root/'file-manifest.json',h.ROOT/'file-manifest.json')
print(json.dumps(receipt,indent=2),flush=True)
