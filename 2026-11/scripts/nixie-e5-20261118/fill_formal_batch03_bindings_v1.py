"""Bind a real completed leaf to the reviewed formal draft; builder remains authoritative."""
import argparse,hashlib,json
from pathlib import Path
HERE=Path(__file__).resolve().parent
RUNTIME='/mnt/c/Users/wsy/.codex/.chatgpt-projects/g-p-6ac77216a6748191a1366b0ecbff35d8/artifacts/nixie-e5-20261118'
def sha(p):return hashlib.sha256(Path(p).read_bytes()).hexdigest()
def load(p):return json.loads(Path(p).read_text(encoding='utf-8-sig'))
p=argparse.ArgumentParser();p.add_argument('--leaf',type=Path,required=True);p.add_argument('--output',type=Path,required=True);a=p.parse_args()
draft=HERE/'e5-final-manifest-bindings-batch03-draft-v1.json'
if sha(draft)!='fe8e5b58732de96aac40fe134cfc5f4cab88fbab520e80c99c9e0ca0c84c6f5c':raise RuntimeError('Reviewed draft changed')
value=load(draft);leaf=a.leaf.resolve(strict=True)
if leaf.parent!=HERE or load(leaf).get('status')!='PASS':raise RuntimeError('Actual local PASS leaf required')
raw=HERE/'e5_preformal_raw_audit_v5.py';digest=sha(raw)
if digest!='e7bb45cc0effe5162d480b7ce12e295016bc8f54f00d4a55463d4e3ee6622012':raise RuntimeError('Frozen raw checker changed')
for key in ('formal_raw_adapter','raw_validation_checker'):value['components'][key]=dict(path=RUNTIME+'/'+raw.name,sha256=digest)
value['raw_validation_checker_sha256']=digest
value['preformal_gates']=dict(path=RUNTIME+'/'+leaf.name,sha256=sha(leaf))
value['status']='COMPLETE_EXPLICIT_BINDINGS_AWAITING_FINAL_BUILDER_CHECK'
value['finalization']=dict(actual_leaf_bound=True,formal_manifest_created=False,source_draft_sha256=sha(draft),binding_writer_sha256=sha(__file__))
with a.output.open('x',encoding='utf-8') as f:json.dump(value,f,indent=2);f.write('\n')
print(json.dumps(dict(path=str(a.output),sha256=sha(a.output))))
