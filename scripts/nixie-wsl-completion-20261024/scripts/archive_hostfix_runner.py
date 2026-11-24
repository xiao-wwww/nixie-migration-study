"""Recover the exact pre-watchdog script bytes and verify against run-time SHA."""
import json,hashlib
from pathlib import Path
import launcher as h
raw=(h.SCRIPTS/'run_capacity.py').read_bytes()
begin=raw.index(b'    watched=[');end=raw.index(b'    def spawn',begin)
old=(raw[:begin]+raw[end:]).replace(b';check_runtime_failure();next_sample',b';next_sample')
digest=hashlib.sha256(old).hexdigest()
refs=[]
for d in (h.ROOT/'capacity-runs').glob('*-hybrid-hostfix-gate-*'):
    meta=json.loads((d/'metadata.json').read_text())
    assert meta['runner_sha256']==digest,(d,meta['runner_sha256'],digest)
    refs.append(str(d))
assert refs
folder=h.MIRROR/'scripts-history/capacity-hostfix-driver';folder.mkdir(parents=True,exist_ok=True)
(folder/'run_capacity.py').write_bytes(old)
h.save_json(folder/'receipt.json',dict(sha256=digest,runs=refs,
    provenance='Exact reconstruction by reversing only the documented watchdog insertion; bytes match every recorded run-time SHA. Not claimed as a prelaunch copy.'))
print(json.dumps(dict(sha256=digest,runs=refs)))
