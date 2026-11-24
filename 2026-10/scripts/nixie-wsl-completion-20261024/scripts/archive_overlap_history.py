"""CPU-only reconstruction of exact first probe, verified against run hashes."""
import hashlib,json
from pathlib import Path

base=Path(__file__).resolve().parent.parent
current=(base/'scripts/overlap_probe.py').read_text()
history=base/'scripts-history/overlap';history.mkdir(parents=True,exist_ok=True)
if (history/'receipt.json').exists():raise FileExistsError('History already archived; do not overwrite')
(history/'v2-checksum-before-emitter-fix.py').write_text(current)
old=current.replace('  unsigned n=0; unsigned long long iterations=0;','  unsigned n=0;')
old=old.replace('    ++iterations;\n','')
old=old.replace('      out[4+n*4]=now; out[5+n*4]=sm; out[6+n*4]=x; out[7+n*4]=iterations;',
                '      out[4+n*3]=now; out[5+n*3]=sm; out[6+n*3]=x;')
start=old.index('\ndef advance_checksum(');end=old.index('\ndef api(',start)
old=old[:start]+old[end:]
old=old.replace('count_limit=8192; elements=4+4*count_limit; nbytes=elements*8',
                'count_limit=8192; elements=4+3*count_limit; nbytes=elements*8')
old=old.replace('samples=[[int(host[4+i*4]),int(host[5+i*4]),int(host[6+i*4]),int(host[7+i*4])] for i in range(n)]',
                'samples=[[int(host[4+i*3]),int(host[5+i*3]),int(host[6+i*3])] for i in range(n)]')
old=old.replace('            verify_checksums(samples,tag)\n','')
old=old.replace('                sample_capacity_exhausted=n==count_limit,checksum_validated=True,\n                host_launch_ns=launch_bounds[lane],host_sync_end_ns=sync_end)',
                '                sample_capacity_exhausted=n==count_limit,host_launch_ns=launch_bounds[lane],host_sync_end_ns=sync_end)')
sha=hashlib.sha256(old.encode()).hexdigest()
runs=Path('/home/biubiu/nixie-experiments/wsl-completion-20261024/overlap-runs')
checked=[]
for path in sorted(runs.glob('20261024-02425*-native-*/payload/metadata.json')):
    meta=json.loads(path.read_text());assert meta['worker_sha256']==sha,(sha,meta['worker_sha256'])
    checked.append(str(path))
assert len(checked)==3,checked
(history/'v1-initial-failed-emitter.py').write_text(old)
receipt=dict(v1_reconstructed_from_exact_reverse_patch=True,v1_sha256=sha,
    verified_against_prelaunch_metadata=checked,v2_sha256=hashlib.sha256(current.encode()).hexdigest(),
    v1_failure='TypeError: duplicate pid in event emitter after first successfully returned device kernel; no completed result',
    v2_status='Checksum extension prepared after v1 launches; never sent as an independently validated cohort')
(history/'receipt.json').write_text(json.dumps(receipt,indent=2)+'\n')
print(json.dumps(receipt))
