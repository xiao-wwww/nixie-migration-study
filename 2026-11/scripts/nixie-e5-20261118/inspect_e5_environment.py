"""Read-only E5 asset/environment identity snapshot; no CUDA computation."""
import hashlib
import importlib.metadata
import json
from pathlib import Path
import subprocess
import time

HERE=Path(__file__).resolve().parent
APPS=Path('/home/biubiu/nixie-experiments/gap-study-20261023/apps')
OLD=HERE.parent/'nixie-e2e4-20261118'
def sha(path):return hashlib.sha256(Path(path).read_bytes()).hexdigest()
def command(argv,cwd=None):return subprocess.check_output(argv,cwd=cwd,text=True,timeout=5).strip()
build=json.loads((OLD/'build-bounded-01/build-manifest.json').read_text())
model=json.loads((APPS/'model-manifest.json').read_text());data=json.loads((APPS/'data-manifest.json').read_text())
records=[]
for base,items in [(Path(model['model_dir']),model['assets']),(APPS/'data/mnist',data['files'])]:
    for item in items:
        path=base/item['file'];observed=sha(path)
        records.append(dict(path=str(path),bytes=path.stat().st_size,sha256=observed,
            matches_manifest=observed==item['sha256'] and path.stat().st_size==item['bytes']))
old_checks=[]
for relative,entry in build['source_files'].items():
    path=Path(build['source_root'])/relative
    old_checks.append(dict(path=str(path),sha256=sha(path),matches=sha(path)==entry['sha256']))
for source_root,expected in [(Path(build['source_root']),build['binary_sha256']),(Path('/home/biubiu/Nixie'),build['original_binary_sha256'])]:
    for name,want in expected.items():
        path=source_root/'target/release'/name;have=sha(path)
        old_checks.append(dict(path=str(path),sha256=have,matches=have==want))
diff=subprocess.check_output(['git','diff','--binary'],cwd='/home/biubiu/Nixie',timeout=5)
gpu=command(['/usr/lib/wsl/lib/nvidia-smi','--query-gpu=name,uuid,driver_version,memory.total,memory.free','--format=csv,noheader,nounits'])
gpu_fields=[part.strip() for part in gpu.split(',')]
existing=[]
for proc in Path('/proc').iterdir():
    if not proc.name.isdigit():continue
    try:
        argv=[part.decode(errors='replace') for part in (proc/'cmdline').read_bytes().split(b'\0') if part]
        if argv and ((Path(argv[0]).name=='nixie' and len(argv)>1 and argv[1]=='daemon') or any(Path(arg).name=='e5_app_worker.py' for arg in argv)):
            existing.append(dict(pid=int(proc.name),argv=argv))
    except (FileNotFoundError,PermissionError,ProcessLookupError):pass
result=dict(schema='e5-readonly-environment-v1',observed_wall_ns=time.time_ns(),monotonic_ns=time.monotonic_ns(),
    model=dict(model_id=model['model_id'],revision=model['revision'],manifest_sha256=sha(APPS/'model-manifest.json')),
    data_manifest_sha256=sha(APPS/'data-manifest.json'),assets=records,previous_source_and_binary_checks=old_checks,
    original_tracked_unstaged_diff_sha256=hashlib.sha256(diff).hexdigest(),
    original_tracked_unstaged_diff_matches=hashlib.sha256(diff).hexdigest()==build['original_diff_sha256'],
    gpu_query=gpu,gpu_uuid_matches=gpu_fields[1]=='GPU-0f63e836-56e0-8291-5916-408b84e513b7',driver_matches=gpu_fields[2]=='621.14',
    packages={name:importlib.metadata.version(name) for name in ('torch','numpy','transformers','safetensors')},
    existing_experiment_processes=existing,wsl_meminfo=Path('/proc/meminfo').read_text(),
    scope='Static identity and point-in-time read-only resource information. No CUDA computation, daemon start, package changes or process termination. Fresh per-run resource guards remain mandatory.')
result['status']='PASS' if all(r['matches_manifest'] for r in records) and all(r['matches'] for r in old_checks) and result['original_tracked_unstaged_diff_matches'] and result['gpu_uuid_matches'] and result['driver_matches'] and not existing else 'FAIL'
with (HERE/'environment-preflight.json').open('x') as stream:json.dump(result,stream,indent=2);stream.write('\n')
print(json.dumps({k:result[k] for k in ('status','model','packages','gpu_query','existing_experiment_processes')}))
raise SystemExit(0 if result['status']=='PASS' else 1)
