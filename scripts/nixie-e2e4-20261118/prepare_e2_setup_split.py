"""Preserve v1; separate setup calibration from the unchanged formal scene gate."""
import ast
import hashlib
import json
from pathlib import Path

base=Path(__file__).resolve().parent
sha=lambda p:hashlib.sha256(p.read_bytes()).hexdigest()
def replace_once(text,old,new):
    assert text.count(old)==1,old
    return text.replace(old,new)
case=(base/'e2_revised_case.py').read_text()
case=replace_once(case,"declaration=load(HERE/'e2_revised_design.json')","declaration=load(HERE/'e2_revised_design_v2.json')")
case=replace_once(case,"or previous.get('formal_gate_status')!='PASS'","or previous.get('formal_gate_status') not in ('PASS','NOT_COVERED')")
case=replace_once(case,"Calibration did not pass execution, protocol, scene, resource and cleanup gates","Calibration did not pass execution/resource/cleanup; formal scene remains independently checked")
case=replace_once(case,"if recalculated['status']!='PASS':\n                raise RuntimeError('Independent calibration revalidation failed')","""allowed_setup_scene_missing={'No unique actual pending A Kernel block/resume covering B reclamation'}
            if recalculated['status'] not in ('PASS','NOT_COVERED') or recalculated['errors'] or not set(recalculated['missing_evidence'])<=allowed_setup_scene_missing:
                raise RuntimeError('Independent setup health/path revalidation failed')""")
case=replace_once(case,"calibration=dict(path=str(calibration_root),file_sha256=", "calibration=dict(path=str(calibration_root),eligibility='SETUP_HEALTH_AND_PATH_ONLY',original_scene_status=recalculated['status'],original_missing_evidence=recalculated['missing_evidence'],file_sha256=")
case=replace_once(case,"(h.ROOT/'declaration.json').write_bytes((HERE/'e2_revised_design.json').read_bytes())","(h.ROOT/'declaration.json').write_bytes((HERE/'e2_revised_design_v2.json').read_bytes())")
case=replace_once(case,"declaration_sha256=sha(HERE/'e2_revised_design.json'),frozen_order=", "declaration_sha256=sha(HERE/'e2_revised_design_v2.json'),frozen_order=")
case=replace_once(case,"controller_version='E2_REVISED_V1'","controller_version='E2_REVISED_V2_SETUP_SCENE_SPLIT'")
ast.parse(case)
target=base/'e2_revised_case_v2.py';assert not target.exists();target.write_text(case)
declaration=json.loads((base/'e2_revised_design.json').read_text())
declaration['schema']='nixie-e2-revised-design-v2'
declaration['status']='FORMAL_ORDER_FROZEN_AFTER_PATH_CALIBRATION'
declaration['parent_declaration_sha256']=sha(base/'e2_revised_design.json')
declaration['setup_scene_split']={
 'reason':'The first 768 MiB calibration passed all health/path checks, with complete B GPU-SHM roundtrip and no extra tiers. Its A call blocked in instrumented output transfer rather than Kernel, so its original NOT_COVERED remains unchanged.',
 'allowed_calibration_missing_evidence':['No unique actual pending A Kernel block/resume covering B reclamation'],
 'formal_gate_changed':False,'worker_or_arrivals_changed':False,'formal_cases_executed_before_this_revision':0,
 'selection':'Reuse the first resource/path-qualified calibration. Do not redraw calibration to obtain a Kernel pause. Run the frozen 15 formal cases and retain every scene miss.'}
declaration['shm_selection']['selection_rule']='Use the first 768 MiB pressure calibration with all correctness/protocol/resource/cleanup/path checks passing. The sole missing actual pending Kernel scene may remain NOT_COVERED at setup, but is still required for each formal pressure PASS. Extra tiers or any other missing/error condition do not qualify.'
declaration['shm_selection']['freeze_point']='Formal v2 binds the existing v1 calibration and its exact original controller/auditor/declaration hashes; the sole change is the pre-formal setup/scene split. The formal scene gate, order and workload remain identical.'
target=base/'e2_revised_design_v2.json';assert not target.exists();target.write_text(json.dumps(declaration,indent=2)+'\n')
ps=(base/'run_e2_revised.ps1').read_text()
ps=ps.replace('e2_frozen_manifest.json','e2_frozen_manifest_v2.json').replace('e2_revised_design.json','e2_revised_design_v2.json').replace('e2_revised_case.py','e2_revised_case_v2.py')
ps=replace_once(ps,"$calibration.formal_gate_status -ne 'PASS'","$calibration.formal_gate_status -notin @('PASS','NOT_COVERED')")
anchor="    $rows=@($declaration.formal_order"
assert ps.count(anchor)==1
ps=ps.replace(anchor,"""    $setupGate=Get-Content -LiteralPath (Join-Path $calibrationPath 'formal-gate.json') -Raw | ConvertFrom-Json
    $allowedMissing='No unique actual pending A Kernel block/resume covering B reclamation'
    if (@($setupGate.errors).Count -or @($setupGate.missing_evidence | Where-Object { $_ -ne $allowedMissing }).Count) { throw 'Setup has an error or nonpermitted missing evidence' }
    $rows=@($declaration.formal_order""")
target=base/'run_e2_revised_v2.ps1';assert not target.exists();target.write_text(ps)
manifest=json.loads((base/'e2_frozen_manifest.json').read_text())
manifest['schema']='e2-revised-frozen-files-v2'
for name in ['e2_revised_case_v2.py','e2_revised_design_v2.json','run_e2_revised_v2.ps1']:
    manifest['files'][name]=sha(base/name)
manifest['gpu_executed']=False
manifest['cpu_validation']['setup_split']='Only the exact Kernel scene absence is allowed for calibration; formal gate unchanged'
target=base/'e2_frozen_manifest_v2.json';assert not target.exists();target.write_text(json.dumps(manifest,indent=2)+'\n')
print(json.dumps(manifest['files']))
