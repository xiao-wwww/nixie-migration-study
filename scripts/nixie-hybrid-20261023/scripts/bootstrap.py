"""Record the prior sealed baseline and this phase's live environment; no GPU work."""
import hashlib
import json
from pathlib import Path
import shutil
import launcher as h

h.ROOT.mkdir(parents=True,exist_ok=True)
baseline=h.ROOT/'baseline-from-research-b';baseline.mkdir(exist_ok=True)
previous=Path('/home/biubiu/nixie-experiments/auto-residency-20261023/source-final')
shutil.copytree(previous,baseline/'source-final',dirs_exist_ok=True)
manifest=json.loads((previous/'manifest.json').read_text())
h.save_json(baseline/'reference.json',dict(status='SEALED_PRIOR_PHASE_BASELINE',
    source=str(previous),manifest=manifest,
    prior_archive_sha256='c078f59c00262883a016e78fae37c6ab753c1219757d4e5d909514769255639d',
    current_phase='Hybrid single-GPU controlled runtime-API prototype; source under implementation; no new GPU result inferred'))
h.mirror(baseline)
h.audit()
print('HYBRID_PHASE_BOOTSTRAP_COMPLETE',flush=True)
