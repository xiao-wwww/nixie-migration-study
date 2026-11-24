"""Read-only byte verification of the final independent analysis artifacts."""
import hashlib,json
from pathlib import Path

canonical=Path('/home/biubiu/nixie-experiments/wsl-completion-20261024')
mirror=Path('/mnt/c/Users/wsy/.codex/.chatgpt-projects/g-p-6ac77216a6748191a1366b0ecbff35d8/artifacts/nixie-wsl-completion-20261024')
directories=['analysis/final-cohort-phases-v2','analysis/phase-readout-final-v2']
files=['analysis/render_phase_readout.py','review/terminal-completed-cohorts-final.json','review/final-phase-terminal-audit.md','review/mixed-window-lifetime-paired-audit.md','review/mixed-052829-lifetime-audit.json','review/mixed-053707-lifetime-audit.json','review/mixed-054643-lifetime-audit.json','review/cohort-phase-batch-freeze-v2.json','review/final-aggregation-independent-review-v5.md','review/mixed-window48-design-independent-review.md']
paths=set(files)
for directory in directories:
    for root in [canonical,mirror]:
        paths.update(str(p.relative_to(root)) for p in (root/directory).rglob('*') if p.is_file())
entries=[];errors=[]
for rel in sorted(paths):
    a=canonical/rel;b=mirror/rel
    if not a.is_file() or not b.is_file():errors.append(rel+': missing counterpart');continue
    ad=a.read_bytes();bd=b.read_bytes();digest=hashlib.sha256(ad).hexdigest()
    if ad!=bd:errors.append(rel+': bytes differ')
    entries.append(dict(path=rel,bytes=len(ad),sha256=digest))
report=dict(status='PASS' if not errors else 'FAIL',files=len(entries),bytes=sum(e['bytes'] for e in entries),errors=errors,entries=entries,
    scope='Final analysis and selected audit documents only; original raw corpus mirror has separate root evidence receipt.')
for root in [canonical,mirror]:
    with (root/'review/final-phase-artifact-mirror.json').open('x') as f:json.dump(report,f,indent=2);f.write('\n')
print(json.dumps({k:report[k] for k in ['status','files','bytes','errors']}))
raise SystemExit(bool(errors))
