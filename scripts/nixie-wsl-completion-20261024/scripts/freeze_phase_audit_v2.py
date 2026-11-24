"""CPU-only provenance and regression receipt for final host-phase audit."""
import hashlib,json,shutil,subprocess,sys
from pathlib import Path

scripts=Path(__file__).resolve().parent
mirror=scripts.parent
canonical=Path('/home/biubiu/nixie-experiments/wsl-completion-20261024')
files=['batch_phase_analysis.py','test_batch_phase_analysis.py','audit_terminal_completed_cohorts.py','test_terminal_cohort_coverage.py','test_mixed_window48_independent.py']
tests=[]
for pattern in ['test_batch_phase_analysis.py','test_terminal_cohort_coverage.py','test_mixed_window48_independent.py']:
    cmd=[sys.executable,'-m','unittest','discover','-s',str(scripts),'-p',pattern,'-v']
    p=subprocess.run(cmd,stdout=subprocess.PIPE,stderr=subprocess.STDOUT,text=True)
    name=pattern.removesuffix('.py').replace('_','-')+'-final-v2.log'
    for root in [canonical,mirror]:
        with (root/'review'/name).open('x') as f:f.write(p.stdout)
    tests.append(dict(pattern=pattern,exit_code=p.returncode,log='review/'+name))
    if p.returncode:raise SystemExit('CPU test failed: '+pattern)
snapshot=canonical/'scripts-snapshot'/'phase-audit-v2';snapshot.mkdir(parents=True,exist_ok=False)
receipts=[]
for name in files:
    data=(scripts/name).read_bytes();(snapshot/name).write_bytes(data)
    receipts.append(dict(name=name,sha256=hashlib.sha256(data).hexdigest(),bytes=len(data)))
report=dict(version='phase-audit-v2',scope='CPU host phase and independent coverage analysis only; no raw result modification or GPU calls',tests=tests,files=receipts)
for root in [canonical,mirror]:
    with (root/'review'/'cohort-phase-batch-freeze-v2.json').open('x') as f:json.dump(report,f,indent=2);f.write('\n')
for name in ['mixed-window48-design-independent-review.md','mixed-window-lifetime-paired-audit.md','mixed-053707-lifetime-audit.json','final-aggregation-independent-review-v5.md']:
    shutil.copy2(mirror/'review'/name,canonical/'review'/name)
print(json.dumps(report))
