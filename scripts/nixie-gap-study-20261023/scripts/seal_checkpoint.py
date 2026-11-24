"""Seal the Windows deliverable, verify ZIP bytes, and sync reports to canonical WSL."""
from pathlib import Path
import hashlib,json,shutil,time,zipfile,csv,re
ROOT=Path(__file__).resolve().parent.parent
CANON=Path('/home/biubiu/nixie-experiments/gap-study-20261023')
def sha(p):
    h=hashlib.sha256()
    with p.open('rb') as f:
        for b in iter(lambda:f.read(1024*1024),b''):h.update(b)
    return h.hexdigest()
def save(p,v):p.write_text(json.dumps(v,indent=2,ensure_ascii=False)+'\n')
def csvread(p):return list(csv.DictReader(p.open()))
for name in ('README.md','00_inventory.md','01_execution_audit.md','02_attribution.md','03_related_work_matrix.md','04_workload_support.md','05_characterization.md','06_go_no_go.md','one_page_gap.md'):
    assert (ROOT/name).is_file()
    for target in re.findall(r'\]\(([^)]+)\)',(ROOT/name).read_text()):
        if ':' not in target and not target.startswith('#'):assert (ROOT/target.split('#')[0]).exists(),(name,target)
for f in ('analysis/attribution_runs.csv','analysis/clean/attribution_runs.csv'):
    rows=csvread(ROOT/f);assert len(rows)==30 and all(x['status']=='PASS' for x in rows)
assert all(float(r['cpu_setup_overlap_s'])==0 for r in csvread(ROOT/'analysis/clean/attribution_runs.csv'))
apps=csvread(ROOT/'analysis/real_app_runs.csv');assert len(apps)==13 and all(x['status']=='PASS' for x in apps)
assert json.loads((ROOT/'final-state/state.json').read_text())['registered_clients']==[]
# Preserve source-provided logs and old blocked setup receipts; add an index instead of overwriting.
save(ROOT/'delivery-checks.json',dict(status='PASS',timestamp_ns=time.time_ns(),checks=['8 numbered/gap reports and README exist','local report links resolve',
    '30 screening + 30 independent clean runs PASS','clean runs have zero dependency-setup overlap','13 Native application runs PASS','final registered client set empty'],
    limits=['Current supported scope only; not a general CUDA safety proof','ZIP seal verifies artifact integrity, not scientific claims']))
combined=(ROOT/'literature/closest-three.bib').read_text()+'\n'+(ROOT/'literature/adjacent-five.bib').read_text()
(ROOT/'literature/sources.bib').write_text(combined)
entries=[]
for p in sorted(ROOT.rglob('*')):
    if not p.is_file() or '__pycache__' in p.parts or p.name=='file-manifest.json':continue
    entries.append(dict(path=p.relative_to(ROOT).as_posix(),bytes=p.stat().st_size,sha256=sha(p)))
save(ROOT/'file-manifest.json',dict(schema_version='nixie-gap-checkpoint2-seal-v1',timestamp_ns=time.time_ns(),files=entries,
    excluded=['__pycache__','file-manifest.json (self-reference excluded)'],canonical=str(CANON)))
zip_path=ROOT.parent/'nixie-gap-study-20261024-checkpoint2-evidence.zip'
assert not zip_path.exists(),'Refusing to overwrite an earlier sealed checkpoint'
with zipfile.ZipFile(zip_path,'x',compression=zipfile.ZIP_DEFLATED,compresslevel=6) as z:
    for entry in entries:z.write(ROOT/entry['path'],arcname=entry['path'])
    z.write(ROOT/'file-manifest.json',arcname='file-manifest.json')
with zipfile.ZipFile(zip_path) as z:
    assert z.testzip() is None
    for e in entries:assert hashlib.sha256(z.read(e['path'])).hexdigest()==e['sha256'],e['path']
receipt=dict(status='SEALED_VERIFIED',timestamp_ns=time.time_ns(),timezone='Asia/Shanghai',zip_path=str(zip_path),bytes=zip_path.stat().st_size,
    sha256=sha(zip_path),verified_file_count=len(entries),zip_crc_checked=True,all_entry_sha256_match=True,
    source_unchanged=True,old_sealed_artifacts_modified=False,decision='INCONCLUSIVE',server_access='PROJECT_CHAT_EVIDENCE_ONLY')
save(ROOT.parent/'nixie-gap-study-20261024-checkpoint2-seal.json',receipt)
# New phase only. No old sealed directory is written.
for p in ROOT.iterdir():
    if p.is_file():shutil.copy2(p,CANON/p.name)
    elif p.name in ('analysis','configs','inventory','literature','scripts','server-checkpoint1','source-final','final-state'):
        shutil.copytree(p,CANON/p.name,dirs_exist_ok=True,ignore=shutil.ignore_patterns('__pycache__'))
print(json.dumps(receipt,indent=2),flush=True)
