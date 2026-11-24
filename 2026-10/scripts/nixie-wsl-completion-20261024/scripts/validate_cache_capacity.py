"""Independent CPU validation of the separately instrumented cache-aware pilot.

Does not relax validate_capacity's exact-worker-SHA rule. This new cohort has an
explicitly reviewed source diff and compares all numerical results to the old
worker, while separately checking that cache trimming preserved live state.
"""
import argparse, csv, hashlib, json
from pathlib import Path
from run_cache_capacity import MARGIN, STEPS, WIDTH, measured_calibration, stage_projection, read
from run_cublas import records
import launcher as h


NUMERICAL = ['seed','width','batch','steps','effective_samples','evaluation_samples',
             'initial_state_sha256','final_state_sha256','loss_sha256','initial_loss','last_loss','test_accuracy']


def compare_numerical(actual, reference, losses, reference_losses):
    errors = [key+' differs' for key in NUMERICAL if actual.get(key) != reference.get(key)]
    if losses != reference_losses or len(losses) != STEPS:
        errors.append('complete ordered loss sequence differs')
    if hashlib.sha256(json.dumps(losses).encode()).hexdigest() != actual.get('loss_sha256'):
        errors.append('loss list hash differs from result')
    return errors


def validate(path):
    d = Path(path)
    meta, result = read(d/'metadata.json'), read(d/'results.json')
    errors, numerical = [], {}
    if result.get('status') != 'PASS' or result.get('exit_codes') != {'train0':0,'train1':0} or result.get('sampler_exit_code') != 0:
        errors.append('source workload/sampler did not complete successfully')
    if result.get('errors'):
        errors.append('source controller recorded errors')
    if (meta.get('backend'),meta.get('width'),meta.get('steps'),meta.get('jobs'),meta.get('batch')) != ('native',WIDTH,STEPS,2,128):
        errors.append('unexpected fixed pilot configuration')
    if meta.get('external_arrivals') != {'train0':meta.get('arrival_ns'),'train1':meta.get('arrival_ns')}:
        errors.append('common external arrival is not preserved')
    freeze = read(h.SCRIPTS.parent/'review/cache-capacity-freeze.json')
    if meta.get('worker_sha256') != freeze.get('cache_worker_sha256') or meta['calibration'].get('original_worker_sha256') != freeze.get('original_worker_sha256'):
        errors.append('worker identities differ from separately reviewed numerical-equivalence freeze')
    if meta.get('runner_sha256') != freeze.get('runner_sha256'):
        errors.append('runner differs from reviewed serial-compute safety controller')
    refs = [Path(x['path']) for x in meta['calibration']['references']]
    calibration = measured_calibration(refs)
    if json.loads(json.dumps(calibration)) != meta['calibration']:
        errors.append('calibration metadata differs from raw measured solos')
    logs = {}
    for index, job in enumerate(['train0','train1']):
        actual, reference = read(d/(job+'.result.json')), read(refs[index]/'train0.result.json')
        logs[job] = records(d/(job+'.log'))
        completion = [e for e in logs[job] if e.get('event') == 'complete']
        if completion != [actual] or result.get('workers',{}).get(job) != actual or not actual.get('success'):
            errors.append(job+' raw completion/result mismatch')
        initialize = [e for e in logs[job] if e.get('event') == 'initialize']
        if len(initialize) != 1 or initialize[0].get('backend') != 'native' or initialize[0].get('cohort') != 'NATIVE_CACHE_AWARE_REAL_MNIST_SERIAL_COMPUTE':
            errors.append(job+' unexpected actual worker cohort')
        losses, ref_losses = read(d/(job+'.losses.json')), read(refs[index]/'train0.losses.json')
        numerical[job] = compare_numerical(actual, reference, losses, ref_losses)
        errors += [job+': '+x for x in numerical[job]]
        updates = [x for x in logs[job] if x.get('event') == 'optimizer_step']
        if [x.get('step') for x in updates] != list(range(1,STEPS+1)) or [x.get('loss') for x in updates] != losses:
            errors.append(job+' optimizer event work count/loss mismatch')
        requests = sorted(d.glob(job+'.stage-*.request.json'))
        if len(requests) != 4:
            errors.append(job+' missing exact four stage requests')
        for request in requests:
            req, approval = read(request), read(d/request.name.replace('.request.json','.allow.json'))
            expected = stage_projection(req, approval['physical'], calibration)
            if approval.get('allow') is not True or not expected['admit'] or approval['check'] != expected:
                errors.append(job+' stage approval not backed by measured peak + 256MiB margin')
            if approval['monotonic_ns'] < req['monotonic_ns']:
                errors.append(job+' approval precedes request')
        declared_asset = calibration['references'][index].get('data_manifest')
        if declared_asset and declared_asset.get('sha256') != meta.get('data_manifest',{}).get('sha256'):
            errors.append(job+' immutable asset manifest mismatch')
    trim = read(d/'train0.cache-trim.json')
    if [e for e in logs['train0'] if e.get('event') == 'cache_trim_complete'] != [trim]:
        errors.append('cache receipt/raw log mismatch')
    for key in ['state_sha256','gradient_sha256']:
        if trim['before'].get(key) != trim['after'].get(key) or not trim['before'].get(key):
            errors.append('live '+key+' changed across empty_cache')
    if trim['before']['memory']['allocated_bytes'] != trim['after']['memory']['allocated_bytes']:
        errors.append('live allocated byte count changed across empty_cache')
    if trim['after']['memory']['reserved_bytes'] >= trim['before']['memory']['reserved_bytes']:
        errors.append('no allocator-cache reduction was observed')
    if any(trim[phase]['physical']['free_bytes'] < 1024*h.MIB for phase in ['before','after']):
        errors.append('cache-trim NVML snapshot crossed GPU safety floor')
    manifests = {x.get('phase'):x['storages'] for x in logs['train0'] if x.get('event') == 'storage_manifest'}
    if manifests.get('cache_trim_before') != manifests.get('cache_trim_after') or not manifests.get('cache_trim_before'):
        errors.append('model/gradient/Adam storage identities changed or absent')
    stores = manifests.get('cache_trim_after',[])
    if len(stores) != 24 or len({x['ptr'] for x in stores}) != 24:
        errors.append('expected 6 parameter + 6 gradient + 12 Adam moment live storages')
    sequence = [json.loads(line) for line in (d/'controller-sequence.jsonl').read_text().splitlines() if line.strip()]
    if sequence != result.get('sequence'):
        errors.append('controller sequence raw/result mismatch')
    def one(event, job=None):
        values = [e for e in sequence if e.get('event') == event and (job is None or e.get('job') == job)]
        if len(values) != 1:
            raise ValueError('expected one sequence event '+event+' '+str(job))
        return values[0]
    first_ready = read(d/'train0.first-step-ready.json')
    a_release = [e for e in logs['train0'] if e.get('event') == 'first_step_released']
    b_launch, b_exit = one('launched','train1'), one('train1_os_exit_observed')
    if not (trim['monotonic_ns'] <= first_ready['monotonic_ns'] <= b_launch['monotonic_ns'] < b_exit['monotonic_ns']):
        errors.append('B did not start strictly after A trimmed and held')
    if len(a_release) != 1 or a_release[0]['monotonic_ns'] < b_exit['monotonic_ns']:
        errors.append('A resumed before B OS exit was observed')
    if b_exit.get('exit_code') != 0 or b_exit['monotonic_ns'] < result['workers']['train1']['monotonic_ns']:
        errors.append('B OS-exit observation precedes its complete result')
    for job in ['train0','train1']:
        launch = one('launched',job)
        if launch.get('pid') != result['workers'][job].get('pid') or launch.get('arrival_ns') != meta['arrival_ns']:
            errors.append(job+' launch identity/arrival differs from actual worker')
    for event in logs['train0']:
        if event.get('event') == 'optimizer_step' and event.get('step',0) > 1 and event['monotonic_ns'] <= b_exit['monotonic_ns']:
            errors.append('post-trim concurrent optimizer execution occurred')
    if logs['train1'] and any(x.get('event') == 'cache_trim_complete' for x in logs['train1']):
        errors.append('unreviewed B cache mutation')
    for job in ['train0','train1']:
        admission = one('launch_admission',job)
        from capacity_math import safety_admission
        check = safety_admission(admission['physical']['gpu_free_bytes'],admission['physical']['mem_available_bytes'],
                                 calibration['physical_peak_increment_bytes']+MARGIN,768*h.MIB)
        if admission.get('check') != check or not check['admit']:
            errors.append(job+' launch lacks safe measured solo peak plus margin')
    resume = one('train0_resume_admission')
    expected = stage_projection(dict(stage=4,reserved_bytes=first_ready['reserved_bytes']),resume['physical'],calibration)
    if resume.get('check') != expected or not expected['admit']:
        errors.append('A resume lacks safe measured peak plus margin')
    resources = result.get('resource_samples',[])
    sampled = list(csv.DictReader((d/'status.csv').open()))
    if not resources or not sampled:
        errors.append('physical monitoring evidence missing')
    if any(not x.get('gpu_free_bytes') or not x.get('mem_available_bytes') for x in sampled):
        errors.append('physical sampler has unsupported/missing safety data')
    samples = resources + [dict(gpu_free_bytes=int(float(x['gpu_free_bytes'])),mem_available_bytes=int(float(x['mem_available_bytes'])))
                           for x in sampled if x.get('gpu_free_bytes') and x.get('mem_available_bytes')]
    if any(x['gpu_free_bytes'] < 1024*h.MIB or x['mem_available_bytes'] < 1536*h.MIB for x in samples):
        errors.append('observed GPU/RAM safety floor violation')
    b_stores = [x['storages'] for x in logs['train1'] if x.get('event') == 'storage_manifest' and x.get('phase') == 'after_first_optimizer_step']
    if len(b_stores) != 1 or len(b_stores[0]) != 24 or sum(x['bytes'] for x in b_stores[0]) != sum(x['bytes'] for x in stores):
        errors.append('B real model/gradient/Adam state footprint differs or is incomplete')
    completion = max(w['monotonic_ns'] for w in result['workers'].values())
    if result.get('completion_ns') != completion or result.get('arrival_to_all_done_s') != (completion-meta['arrival_ns'])/1e9:
        errors.append('completion excludes queue/initialization/trim instrumentation')
    return dict(schema='native-cache-aware-serial-compute-v1',status='PASS' if not errors else 'FAIL',errors=errors,
                numerical=numerical,run_id=d.name,source_status=result['status'],
                cache_reserved_released_bytes=trim['before']['memory']['reserved_bytes']-trim['after']['memory']['reserved_bytes'],
                cache_nvml_free_change_bytes=trim['after']['physical']['free_bytes']-trim['before']['physical']['free_bytes'],
                live_tensor_storage_bytes=sum(x['bytes'] for x in stores),arrival_to_all_done_s=result.get('arrival_to_all_done_s'),
                coexisting_training_storage_bytes=2*sum(x['bytes'] for x in stores),
                evidence_scope='Unchanged real live state can coexist while compute is serial and cache trimming is cooperative; does not establish simultaneous physical oversubscription or transparent concurrency.',
                worker_diff_freeze=freeze,validator_sha256=hashlib.sha256(Path(__file__).read_bytes()).hexdigest())


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('run',type=Path)
    parser.add_argument('--output',type=Path,required=True)
    args = parser.parse_args()
    try:
        report = validate(args.run)
    except Exception as error:
        report = dict(status='INCONCLUSIVE',error=repr(error),run_id=args.run.name)
    args.output.write_text(json.dumps(report,indent=2)+'\n')
    print(json.dumps(report))
    raise SystemExit(0 if report['status'] == 'PASS' else 1)
