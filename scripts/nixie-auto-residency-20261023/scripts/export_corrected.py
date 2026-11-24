"""Finalize the audited cohort summary without rerunning GPU work or restarting daemon."""
import hashlib
import json
from pathlib import Path
import shutil
import time
import zipfile
from finish_stage import h,read,run_analysis,write_report

run_analysis('analyze_switch_and_mixed')
stats=read(h.ROOT/'reports/switch_cpu_summary.json')
assert len(stats['cohort_run_ids'])==3 and stats['switch_count']==81
assert stats['migration_workload_switches']['switch_cpu_ms']['N']==15
assert stats['total_launch_waits']==stats['matched_launch_waits']==81
config=read(h.ROOT/'handoff-daemon.json')
assert h.daemons()==[config['daemon_pid']]
h.check_shm(config['daemon_pid'])
_,processes=h.command(h.ROOT/'reports','handoff-processes',[h.NIXIE,'status','process','--json'])
assert json.loads(processes)==[]
groups=[r for r in read(h.ROOT/'research-b/summary.json')['groups'] if r['cohort']=='v2-cleanup-guard']
assert len(groups)==6 and all(r['N_total']==r['N_pass']==6 for r in groups)
write_report(groups,config)
h.save_json(h.ROOT/'reports/summary-audit.json',dict(
    correction='Dedicated three-run dual-task switching cohort is separated from later Research B three-task runs.',
    raw_logs_changed=False,run_results_changed=False,
    primary_switch_count=81,primary_workload_switches_with_copy=15,
    all_instrumented_switches=stats['all_instrumented_switch_count']))
shutil.copytree(h.SCRIPTS,h.ROOT/'scripts',dirs_exist_ok=True,ignore=shutil.ignore_patterns('__pycache__'))
files=[]
for path in sorted(h.ROOT.rglob('*')):
    if path.is_file() and path.name!='file-manifest.json' and '__pycache__' not in path.parts:
        data=path.read_bytes();files.append(dict(path=str(path.relative_to(h.ROOT)),bytes=len(data),sha256=hashlib.sha256(data).hexdigest()))
h.save_json(h.ROOT/'file-manifest.json',dict(created_timestamp_ns=time.time_ns(),files=files))
copied=0
for source in sorted(h.ROOT.rglob('*')):
    if not source.is_file() or '__pycache__' in source.parts:continue
    relative=source.relative_to(h.ROOT)
    # Each run/build/daemon/audit has already been mirrored on completion.
    # The canonical, fully verified archive below always includes these raw files.
    if relative.parts[0] in ('runs','builds','daemons','env'):continue
    target=h.MIRROR/relative
    old=target.stat() if target.exists() else None;new=source.stat()
    if old and old.st_size==new.st_size and abs(old.st_mtime_ns-new.st_mtime_ns)<=1000:continue
    target.parent.mkdir(parents=True,exist_ok=True);shutil.copy2(source,target);copied+=1
print(f'INCREMENTAL_MIRROR_COMPLETE copied={copied} manifest_files={len(files)}',flush=True)
name='nixie-auto-residency-20261023-evidence.zip'
archive=h.ROOT.parent/name;target=h.MIRROR.parent/name
assert not archive.exists() and not target.exists(),'Existing archive must be preserved'
with zipfile.ZipFile(archive,'w',compression=zipfile.ZIP_DEFLATED,compresslevel=6) as bundle:
    for path in sorted(h.ROOT.rglob('*')):
        if path.is_file() and '__pycache__' not in path.parts:bundle.write(path,str(path.relative_to(h.ROOT)))
print('ZIP_CREATED_VERIFYING',flush=True)
with zipfile.ZipFile(archive) as bundle:
    assert bundle.testzip() is None
    for entry in files:
        data=bundle.read(entry['path'])
        assert len(data)==entry['bytes'] and hashlib.sha256(data).hexdigest()==entry['sha256'],entry['path']
digest=hashlib.sha256(archive.read_bytes()).hexdigest()
shutil.copy2(archive,target)
assert hashlib.sha256(target.read_bytes()).hexdigest()==digest
info=dict(path=str(target),bytes=target.stat().st_size,sha256=digest,
    manifest_verified_files=len(files),crc_verified=True,raw_logs_changed=False)
h.save_json(target.with_suffix('.manifest.json'),info)
print('EVIDENCE_BUNDLE='+json.dumps(info),flush=True)
