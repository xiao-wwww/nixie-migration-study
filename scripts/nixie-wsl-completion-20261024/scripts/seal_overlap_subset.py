"""Copy completed overlap/MPS evidence and verify every copied byte hash."""
import hashlib,json,shutil,time
from pathlib import Path

src=Path('/home/biubiu/nixie-experiments/wsl-completion-20261024')
dest=Path('/mnt/c/Users/wsy/.codex/.chatgpt-projects/g-p-6ac77216a6748191a1366b0ecbff35d8/artifacts/nixie-wsl-completion-20261024')
names=['mps-runs','overlap-runs','cupti-runs','mps-driver-baseline','overlap-analysis','overlap-audit']
rows=[]
for name in names:
    for p in sorted((src/name).rglob('*')):
        if p.is_file():
            target=dest/p.relative_to(src);a=hashlib.sha256(p.read_bytes()).hexdigest()
            if not target.exists() or hashlib.sha256(target.read_bytes()).hexdigest()!=a:
                target.parent.mkdir(parents=True,exist_ok=True);shutil.copy2(p,target)
            b=hashlib.sha256(target.read_bytes()).hexdigest()
            assert a==b,(p,target)
            rows.append(dict(path=str(p.relative_to(src)),bytes=p.stat().st_size,sha256=a))
result=dict(timestamp_ns=time.time_ns(),source=str(src),destination=str(dest),all_hashes_match=True,files=len(rows),
    total_bytes=sum(r['bytes'] for r in rows),gpu_actions=False,entries=rows)
manifest=dest/'review/overlap-mirror-manifest.json'
if manifest.exists():
    prior=dest/'review/overlap-mirror-manifest-pre-final-metrics.json'
    if not prior.exists():shutil.copy2(manifest,prior)
manifest.write_text(json.dumps(result,indent=2)+'\n')
print(json.dumps({k:v for k,v in result.items() if k!='entries'}))
