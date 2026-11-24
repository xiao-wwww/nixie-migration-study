from pathlib import Path
import hashlib,json,shutil,subprocess
import launcher as h
h.ROOT.mkdir(parents=True,exist_ok=True)
d=h.ROOT/'baseline-v3';d.mkdir(exist_ok=True)
old=Path('/home/biubiu/nixie-experiments/gap-study-20261023/source-final')
shutil.copytree(old,d/'source-final',dirs_exist_ok=True)
baseline=json.loads((old/'build-manifest.json').read_text())
for p in (Path(h.NIXIE),h.REPO/'target/release/libnixiesidecar.so'):
    assert hashlib.sha256(p.read_bytes()).hexdigest()==baseline['binary_sha256'][p.name]
    shutil.copy2(p,d/p.name)
assert hashlib.sha256(subprocess.check_output(['git','diff','--binary','HEAD'],cwd=h.REPO)).hexdigest()==baseline['source_diff_sha256']
headerroot=Path('/home/biubiu/nixie-test-venv/lib/python3.10/site-packages/nvidia/cublas')
libraries={str(p):dict(bytes=p.stat().st_size,sha256=hashlib.sha256(p.read_bytes()).hexdigest()) for p in list((headerroot/'include').glob('*.h'))+list((headerroot/'lib').glob('*.so.12'))}
h.save_json(d/'reference.json',dict(previous_phase='/home/biubiu/nixie-experiments/gap-study-20261023',baseline=baseline,cublas_files=libraries))
h.mirror(d);h.audit()
print('V3_BASELINE_PRESERVED',flush=True)
