"""Prepare explicit final bindings without accessing GPUs or large libraries."""
import importlib.util,json,hashlib
from datetime import datetime,timezone
from pathlib import Path
HERE=Path(__file__).resolve().parent
def sha(path):return hashlib.sha256(Path(path).read_bytes()).hexdigest()
def js(path):return json.loads(Path(path).read_text(encoding='utf-8-sig'))
def runtime_path(path):
    value=Path(path).resolve().as_posix()
    return '/mnt/'+value[0].lower()+value[2:] if value[1:3]==':/' else value
def binding(path,digest=None):return dict(path=runtime_path(path),sha256=digest or sha(path))
def need(ok,message):
    if not ok:raise ValueError(message)
def write_new(name,value):
    path=HERE/name
    with path.open('x',encoding='utf-8') as stream:json.dump(value,stream,indent=2);stream.write('\n')
    return binding(path)
def main():
    freezes={p:js(HERE/f'cohort-pilot-inputs-v5-{p}.json') for p in ('steady','burst')}
    expected={'steady':'a675af9651f03ae537c77b517533aa4693f7eff23287763d24bbed62e1534bcc','burst':'91dba29ae8dc46666aa3719fc7e102c26d5113bfbe2ed9f3dcdbbe7b658739dd'}
    for pattern,digest in expected.items():need(sha(HERE/f'cohort-pilot-inputs-v5-{pattern}.json')==digest,'Frozen library source changed')
    libraries=freezes['steady']['forward_library_sha256']
    need(libraries==freezes['burst']['forward_library_sha256'] and len(libraries)==2,'Both final profiles must bind the identical two libraries')
    receipts={row['path']:row for row in freezes['steady']['forward_hash_io_receipts']}
    for path,digest in libraries.items():need(receipts[path]['sha256']==digest and receipts[path]['cached_read_fallback'] is False,'Frozen direct-I/O receipt differs')
    forward=write_new('e5-cuda-forward-library-manifest-v1.json',dict(schema='e5-cuda-forward-library-manifest-v1',status='FROZEN_HASH_RECORD_FROM_VERIFIED_INPUT_FREEZES',created_utc=datetime.now(timezone.utc).isoformat(),
        forward_library_sha256=libraries,libraries=[dict(path=path,sha256=digest,bytes=receipts[path]['bytes_read']) for path,digest in libraries.items()],
        source_input_freezes={pattern:binding(HERE/f'cohort-pilot-inputs-v5-{pattern}.json') for pattern in expected},
        verification_scope='Hashes copied from the already executed direct-I/O input freezes. No CUDA library bytes were reread for this derived manifest. Each runtime case retains its existing exact-library direct-I/O verification.',
        large_library_bytes_read_here=0,creator=binding(__file__)))
    builder_path=HERE/'e5_formal_manifest_builder_v2f.py'
    need(sha(builder_path)=='011270ec4f19797548b248217afaf8d9e8fcc666ff574bc508a5ad123ad2c107','Frozen final builder changed')
    spec=importlib.util.spec_from_file_location('e5_bindings_batch02_builder',builder_path);builder=importlib.util.module_from_spec(spec);spec.loader.exec_module(builder)
    result=builder.template_bindings()
    files=dict(formal_controller='e5_cohort_case_v5.py',worker='e5_app_worker_v3.py',formal_admission='e5_formal_admission_v1.py',restore_scheduler='e5_restore_schedule_v1.py',
        native_checker='e5_native_audit_v3.py',role_checker='e5_role_audit_v3.py',whole_case_checker='e5_cohort_audit_v10.py',protocol_checker='e5_protocol_audit_v3.py',
        startup_checker='e5_startup_audit_v7.py',restore_scene_checker='e5_restore_schedule_audit_v2.py',budget_analyzer='e5_calibration_analysis_v3b.py',
        resident_pressure_checker='e5_resident_pressure_audit_v2.py',formal_raw_adapter='e5_preformal_raw_audit_v4.py',raw_validation_checker='e5_preformal_raw_audit_v4.py',
        core_source_manifest='build-e5-01/source-manifest.json',core_build_manifest='build-e5-01/build-manifest.json')
    for key,name in files.items():result['components'][key]=binding(HERE/name)
    ready=js(HERE/'e5-batch02-gate-tools-readiness-v1.json')
    need(result['components']['raw_validation_checker']['sha256']==ready['components']['e5_preformal_raw_audit_v4.py'],'Raw checker readiness identity differs')
    build=js(HERE/'build-e5-01/build-manifest.json')
    for component,file in (('nixie_binary','nixie'),('sidecar_library','libnixiesidecar.so')):
        path=HERE/'build-e5-01/binaries'/file;need(path.is_file(),'Frozen core binary snapshot missing')
        result['components'][component]=binding(path,build['binary_sha256'][file])
    result['components']['cuda_forward_library_manifest']=forward
    result['raw_validation_checker_sha256']=result['components']['raw_validation_checker']['sha256']
    result.update(status='DRAFT_PENDING_SINGLE_FINAL6_LEAF_GATE',batch_id='batch02',formal_launch_authorized=False,
        pilot_plan=binding(HERE/'e5-final6-pilot-batch02-plan-v1.json'),creator=binding(__file__),
        preparation_scope='Small files and metadata only; no GPU/WSL launch, no library reads and no binary snapshot rehash. --final rehashes all component files, including the frozen binary snapshots, before creating a formal manifest.',
        finalization='Create a new copy of these bindings with only preformal_gates.path and preformal_gates.sha256 filled from the actual complete batch02 leaf. Use the frozen v2f builder --kind formal --final with a fresh output; never edit this draft.',
        path_portability='All component, profile and Native approval paths use /mnt/c. The v2f builder maps these to C:/ on Windows, so final manifest creation can run under Windows Python without starting WSL. Physical runtime paths in case rows remain /home/biubiu/nixie-experiments for the later controller.',
        binary_hash_source=binding(HERE/'build-e5-01/build-manifest.json'))
    draft=builder.build(result,final=False)
    need(draft['unresolved_gates']==['MISSING_SINGLE_FINAL6_LEAF_GATE'] and draft['planned_cases']==18 and draft['formal_launch_authorized'] is False,'Unexpected unresolved final binding or authorization')
    report=write_new('e5-final-manifest-bindings-batch02-draft-v1.json',result)
    print(json.dumps(dict(bindings=report,cuda_forward_manifest=forward,unresolved_gates=draft['unresolved_gates'],formal_launch_authorized=False)))
if __name__=='__main__':main()
