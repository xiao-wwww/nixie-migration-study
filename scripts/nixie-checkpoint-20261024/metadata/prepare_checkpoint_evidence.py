"""Read sealed inputs; copy an explicit, bounded reading set into this checkpoint."""
import hashlib
import json
import shutil
import time
import zipfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
ARTIFACTS = ROOT.parent
KEY = ROOT/'evidence'/'key'
MAX_BYTES = 80 * 1024 * 1024
LATEST = 'nixie-wsl-completion-20261024'

def sha(path):
    value = hashlib.sha256()
    with Path(path).open('rb') as stream:
        for block in iter(lambda: stream.read(8*1024*1024), b''):
            value.update(block)
    return value.hexdigest()

def write(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open('x', encoding='utf-8') as handle:
        json.dump(value, handle, indent=2, ensure_ascii=False)

archive_specs = [
    ('nixie-concurrent-20261023/nixie-concurrent-20261023-012537.zip', None, None,
     'Early concurrent experiment archive; no historical external seal was found.'),
    ('nixie-research-20261023-evidence.zip', None,
     '955dee4662a04cfe20fff6c4a9f7ddc37b2a4845d6f95e12513029f10a3b2b41',
     'Historical SHA256 is quoted in nixie-auto-residency-20261023/README.md; no separate external seal file.'),
    ('nixie-auto-residency-20261023-evidence.zip', 'nixie-auto-residency-20261023-evidence.manifest.json', None, 'External manifest'),
    ('nixie-hybrid-20261023-evidence.zip', 'nixie-hybrid-20261023-seal.json', None, 'External seal'),
    ('nixie-gap-study-20261024-checkpoint2-evidence.zip', 'nixie-gap-study-20261024-checkpoint2-seal.json', None, 'External seal'),
    ('nixie-cublas-20261024-evidence.zip', 'nixie-cublas-20261024-seal.json', None, 'External seal'),
    ('nixie-wsl-completion-20261024-evidence.zip', 'nixie-wsl-completion-20261024-seal.json', None, 'External seal'),
]
archives = []
for relative, seal_name, quoted, note in archive_specs:
    source = ARTIFACTS/relative
    before_stat = source.stat()
    seal = json.loads((ARTIFACTS/seal_name).read_text(encoding='utf-8-sig')) if seal_name else None
    expected = (seal.get('archive_sha256') or seal.get('sha256')) if seal else quoted
    digest = sha(source)
    if expected:
        assert digest == expected, (source, digest, expected)
    with zipfile.ZipFile(source) as archive:
        assert archive.testzip() is None, source
        members = archive.infolist()
        top_levels = sorted({r.filename.replace('\\', '/').split('/')[0] for r in members})
    after_stat = source.stat()
    assert (before_stat.st_size, before_stat.st_mtime_ns) == (after_stat.st_size, after_stat.st_mtime_ns)
    row = dict(source_absolute=str(source), source_relative_to_artifacts=relative,
        archive_member='evidence/archives/'+source.name, bytes=before_stat.st_size,
        sha256=digest, expected_sha256=expected, expected_sha256_matches=(digest == expected if expected else None),
        expected_hash_source=seal_name or ('nixie-auto-residency-20261023/README.md' if quoted else None),
        history_note=note, historical_seal=seal,
        current_checkpoint_verification=dict(zip_crc='PASS', member_count=len(members), top_levels=top_levels,
            source_size_and_mtime_unchanged=True, sha256_read=True))
    if seal_name:
        row['seal_source_absolute'] = str(ARTIFACTS/seal_name)
        row['seal_archive_member'] = 'evidence/archives/'+seal_name
        row['seal_sha256'] = sha(ARTIFACTS/seal_name)
    archives.append(row)
    print('ARCHIVE_VERIFIED '+source.name, flush=True)

write(HERE/'archive-inventory.json', dict(schema='checkpoint-archive-inventory-v1',
    created_unix_ns=time.time_ns(), archive_count=len(archives), top_level_evidence_archives=6,
    nested_early_concurrent_archives=1, total_archive_bytes=sum(a['bytes'] for a in archives),
    archives=archives,
    contract='Existing ZIP bytes are not rewritten. They are streamed into the outer checkpoint as ZIP_STORED entries. Archive source paths remain local; archive_member is the portable path inside the new checkpoint. Current SHA/CRC checks do not manufacture a historical seal.'))

rows = []
omitted = []
seen = set()
total = 0

def add(path, role, required=False, max_file_bytes=None):
    global total
    source = ARTIFACTS/path
    if not source.is_file():
        if required:
            raise FileNotFoundError(source)
        return
    if '__pycache__' in source.parts or source.suffix in {'.pyc', '.zip'}:
        return
    relative = source.relative_to(ARTIFACTS).as_posix()
    if relative in seen:
        return
    size = source.stat().st_size
    if (max_file_bytes is not None and size > max_file_bytes) or total+size > MAX_BYTES:
        omitted.append(dict(source_relative=relative, bytes=size, role=role,
            reason='Not duplicated into the bounded reading set; original complete file is retained in the corresponding full ZIP. No truncation performed.'))
        return
    dest = KEY/relative
    dest.parent.mkdir(parents=True, exist_ok=True)
    before = sha(source)
    assert not dest.exists(), dest
    shutil.copy2(source, dest)
    assert sha(dest) == before == sha(source)
    rows.append(dict(source_absolute=str(source), source_relative=relative,
        checkpoint_relative=dest.relative_to(ROOT).as_posix(), bytes=size, sha256=before, role=role))
    total += size
    seen.add(relative)

def tree(relative, role, extensions=None, max_file_bytes=None):
    directory = ARTIFACTS/relative
    if not directory.is_dir():
        return
    for path in sorted(directory.rglob('*')):
        if not path.is_file():
            continue
        if extensions is not None and path.suffix.lower() not in extensions:
            continue
        add(path.relative_to(ARTIFACTS), role, max_file_bytes=max_file_bytes)

# Reading entry points and all-stage numerical summaries come first.
stages = ['nixie-concurrent-20261023', 'nixie-research-20261023', 'nixie-auto-residency-20261023',
          'nixie-hybrid-20261023', 'nixie-gap-study-20261023', 'nixie-cublas-20261024', LATEST]
for stage in stages:
    add(Path(stage)/'README.md', 'stage entry report')
tree('nixie-concurrent-20261023', 'initial dual-process reproduction including original logs', max_file_bytes=2*1024*1024)
for stage in ['nixie-research-20261023', 'nixie-auto-residency-20261023']:
    tree(stage+'/reports', 'historical experiment report and numerical tables', {'.md','.csv','.json','.png','.pdf'}, 2*1024*1024)
tree('nixie-auto-residency-20261023/research-a', 'frozen model and independent prediction analysis', {'.md','.csv','.json','.png','.pdf'}, 2*1024*1024)
tree('nixie-auto-residency-20261023/research-b', 'controlled scheduling and ablation results', {'.md','.csv','.json','.png','.pdf'}, 2*1024*1024)
tree('nixie-hybrid-20261023/analysis', 'controlled Hybrid final and historical cohorts', {'.md','.csv','.json','.png','.pdf'}, 2*1024*1024)
for name in ['00_inventory.md','01_execution_audit.md','02_attribution.md','03_related_work_matrix.md',
             '04_workload_support.md','05_characterization.md','06_go_no_go.md','one_page_gap.md','sources.bib']:
    add(Path('nixie-gap-study-20261023')/name, 'research gap stage report')
tree('nixie-gap-study-20261023/analysis/clean', 'independent attribution confirmation and inherited server evidence', {'.csv','.json','.png','.pdf'}, 2*1024*1024)
tree('nixie-gap-study-20261023/server-checkpoint1', 'historical server checkpoint only; not a new server experiment', {'.md','.json','.txt'}, 2*1024*1024)
for name in ['analysis/application-runs.csv','analysis/summary.json','analysis/probes.json',
             'state-migration-summary.json','migration-app-summary.json','source-final/build-manifest.json',
             'review/abi-audit.md','review/resolver-fallback-audit.md','review/post-completion-quiesce-forensics.md']:
    add(Path('nixie-cublas-20261024')/name, 'cuBLAS ABI, state coverage and failure provenance')

for file in sorted((ARTIFACTS/LATEST).glob('*.json')):
    add(file.relative_to(ARTIFACTS), 'latest complete summary, frozen design or identity record')
add(Path(LATEST)/'evidence_index.csv', 'complete evidence index', required=True)
tree(LATEST+'/review', 'latest correctness audit, limitations and decision records', {'.md','.json'}, 2*1024*1024)
tree(LATEST+'/source-dead-admission-fixed', 'final source reconstruction snapshot', None, 2*1024*1024)
tree(LATEST+'/analysis/final-capacity-v1', 'final explicit membership, aggregate, figures and denominators', {'.json'}, 3*1024*1024)
tree(LATEST+'/analysis/final-capacity-v1/figures-layout-v4', 'final reviewed scientific figures', {'.png','.pdf'}, 3*1024*1024)
tree(LATEST+'/analysis/phase-readout-final-v2', 'final phase and logical lifetime figures', {'.png','.pdf','.md'}, 3*1024*1024)
add(Path(LATEST)/'analysis/final-cohort-phases-v2/index.json', 'all 43 attempt phase analysis', required=True)
for directory in sorted((ARTIFACTS/LATEST/'direct-monitor-cohorts').iterdir()):
    for name in ['design.json','summary.json','completion.json','error.log','cleanup-error.log']:
        add(directory.relative_to(ARTIFACTS)/name, 'predeclared monitor cohort order, denominator and stop outcome')

# One full modern mixed-success raw log, plus a balanced compact raw-run panel.
sample_specs = [
 ('mixed-capacity-runs', '20261024-054643-288046', 'equal-priority Hybrid diagnostic PASS; 10.6179s and 9 service intervals', True),
 ('mixed-capacity-runs', '20261024-054759-914332', 'equal-priority Temporal runtime RAM-floor FAIL', False),
 ('mixed-capacity-runs', '20261024-053707-124986', '48-request source PASS but joint-window INCONCLUSIVE', False),
 ('mixed-capacity-runs', '20261024-052829-705276', '24-request source PASS but joint-window INCONCLUSIVE', False),
 ('capacity-runs', '20261024-040544-476320', 'natural submitted D2H shutdown cancellation; original FAIL and explicit v2 retained', False),
 ('capacity-runs', '20261024-035903-841338', 'W12288 real-state migration feasibility PASS', False),
 ('capacity-runs', '20261024-050624-980341', 'persistent-monitor high-point stale-reading FAIL', False),
 ('capacity-runs', '20261024-051529-822661', 'new final-build W10240 Hybrid capacity PASS', False),
]
data_names = {'metadata.json','results.json','monitor-identity.json','active-request-state-window.json',
 'backend-order-gate.json','independent-mixed-validation.json','independent-capacity-validation.json',
 'independent-capacity-validation-v2.json','sampler-result.json','launcher-error.log','commands.jsonl',
 'launch-commands.jsonl','arrival-design.json','arrivals.jsonl','admission-decisions.jsonl',
 'observed-runtime-failure.json','status-after.log','processes-after.log'}
raw_names = {'daemon.trace.log','daemon.stdout.log','train0.log','train1.log','llm.log','samples.jsonl','status.csv'}
for family, prefix, role, full_llm in sample_specs:
    found = list((ARTIFACTS/LATEST/family).glob(prefix+'*'))
    assert len(found) == 1, (family, prefix, found)
    folder = found[0]
    for path in sorted(folder.iterdir()):
        if path.name in data_names or path.name.endswith(('.result.json','.losses.json','.first-step-ready.json')):
            add(path.relative_to(ARTIFACTS), role+'; exact original record', max_file_bytes=3*1024*1024)
    for path in sorted(folder.iterdir()):
        if path.name in raw_names:
            ceiling = 40*1024*1024 if full_llm and path.name == 'llm.log' else 2*1024*1024
            add(path.relative_to(ARTIFACTS), role+'; unmodified raw log', max_file_bytes=ceiling)

# Include one actual prelaunch refusal, selected from explicit metadata/status.
refusals = []
for directory in sorted((ARTIFACTS/LATEST/'capacity-runs').glob('20261024-051*')):
    result_path = directory/'results.json'
    if result_path.is_file() and json.loads(result_path.read_text()).get('status') == 'NOT_RUN_SAFETY':
        refusals.append(directory)
if refusals:
    tree(str(refusals[0].relative_to(ARTIFACTS)), 'final monitor Native prelaunch safety refusal; not OOM', None, 2*1024*1024)

write(HERE/'key-evidence-manifest.json', dict(schema='checkpoint-key-evidence-selection-v1',
    selected_files=len(rows), selected_bytes=total, byte_budget=MAX_BYTES, files=rows,
    larger_or_budget_omitted_from_reading_set=omitted,
    selection_criteria=['Cover all historical stages and final decisions before examples.',
      'Preserve source PASS, independent INCONCLUSIVE, safety refusal, runtime safety FAIL and post-fix PASS distinctly.',
      'Copy whole files only and verify both source and destination SHA256; never trim logs.',
      'One modern successful mixed raw LLM log is included when the 80MiB reading budget allows it.',
      'All complete original logs remain in byte-identical historical ZIP members under evidence/archives in the outer package.'],
    caveat='The bounded reading set is not a replacement for the full archives. Omitted_from_reading_set does not mean omitted from the checkpoint archive collection.'))
print(json.dumps(dict(archives=len(archives),archive_bytes=sum(a['bytes'] for a in archives),
    key_files=len(rows),key_bytes=total,not_duplicated=len(omitted))), flush=True)
