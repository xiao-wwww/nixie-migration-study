"""Mirror final scripts/reports and archive a self-contained evidence snapshot."""
import hashlib
import json
from pathlib import Path
import shutil
import subprocess
import sys
import zipfile

BASE=Path(__file__).resolve().parent.parent
ROOT=Path('/home/biubiu/nixie-experiments/research-20261023')
subprocess.run([sys.executable,str(BASE/'scripts/write_reports.py')],check=True,stdout=subprocess.DEVNULL)
shutil.copy2(BASE/'env/final/git-diff.log',BASE/'env/final/source.patch')
spec=Path('/mnt/c/Users/wsy/Downloads/Nixie_Work_%E5%90%8E%E7%BB%AD%E5%AE%9E%E9%AA%8C%E4%B8%8E%E7%A0%94%E7%A9%B6%E6%89%A7%E8%A1%8C%E6%96%B9%E6%A1%88.md')
if spec.exists():
    shutil.copy2(spec,BASE/'specification.md')
else:
    (BASE/'specification-reference.json').write_text(json.dumps(dict(
        original_user_path='C:/Users/wsy/Downloads/'+spec.name,
        initially_read_successfully=True,
        packaging_source_available=False,
        note='The original path was no longer accessible at packaging time; no original-text copy was fabricated.'),indent=2))
previous=BASE.parent/'nixie-concurrent-20261023/runs/20261023-012537'
if previous.exists():shutil.copytree(previous,BASE/'prior-evidence/20261023-012537',dirs_exist_ok=True)
for name in ('scripts','reports','prior-evidence'):
    if BASE!=ROOT:
        shutil.copytree(BASE/name,ROOT/name,dirs_exist_ok=True,ignore=shutil.ignore_patterns('__pycache__'))
for name in ('README.md','specification.md','specification-reference.json'):
    if BASE!=ROOT and (BASE/name).exists():shutil.copy2(BASE/name,ROOT/name)
if BASE!=ROOT:shutil.copy2(BASE/'env/final/source.patch',ROOT/'env/final/source.patch')
files=[p for p in BASE.rglob('*') if p.is_file() and '__pycache__' not in p.parts and p.name!='manifest-sha256.json']
manifest={str(p.relative_to(BASE)):hashlib.sha256(p.read_bytes()).hexdigest() for p in sorted(files)}
(BASE/'manifest-sha256.json').write_text(json.dumps(manifest,indent=2,ensure_ascii=False))
if BASE!=ROOT:shutil.copy2(BASE/'manifest-sha256.json',ROOT/'manifest-sha256.json')
archive=BASE.parent/'nixie-research-20261023-evidence.zip'
with zipfile.ZipFile(archive,'w',compression=zipfile.ZIP_DEFLATED,compresslevel=6) as z:
    for p in files+[BASE/'manifest-sha256.json']:
        z.write(p,arcname=str(Path(BASE.name)/p.relative_to(BASE)))
with zipfile.ZipFile(archive) as z:
    failed=z.testzip()
    if failed:raise RuntimeError('Archive validation failed: '+failed)
print(json.dumps(dict(archive=str(archive),bytes=archive.stat().st_size,file_count=len(files)+1,
                    archive_sha256=hashlib.sha256(archive.read_bytes()).hexdigest()),indent=2))
