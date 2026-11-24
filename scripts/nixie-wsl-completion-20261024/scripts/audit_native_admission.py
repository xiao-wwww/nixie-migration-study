"""Read existing Native calibration and hold evidence; never runs GPU."""
import argparse
import hashlib
import json
from pathlib import Path


def read(path):return json.loads(path.read_text())
def rows(path):
    output=[]
    for line in path.read_text().splitlines():
        if line.startswith('{'):output.append(json.loads(line))
    return output
def receipt(path):return dict(path=str(path),bytes=path.stat().st_size,sha256=hashlib.sha256(path.read_bytes()).hexdigest())


def audit(root):
    root=Path(root); summary=read(root/'capacity-native-screening-summary.json')
    solo=[]; paired=[]
    for item in summary:
        folder=Path(item['path']); meta=read(folder/'metadata.json'); result=read(folder/'results.json')
        if item['policy']=='solo':
            job='train0'; complete=result['workers'][job]; records=rows(folder/(job+'.log'))
            first=next(r for r in records if r.get('event')=='allocation_stage_complete' and r.get('stage')==4)
            samples=rows(folder/'samples.jsonl')
            resident=[s for s in samples if first['monotonic_ns']<=s['monotonic_ns']<=complete['end_ns'] and s.get('gpus')]
            increments=[meta['resources_before']['gpu_free_bytes']-s['gpus'][0]['free_bytes'] for s in resident]
            solo.append(dict(run_id=folder.name,width=meta['width'],seed=meta['seed'],steps=meta['steps'],
                physical_solo_peak_increment_bytes=result['sampled_solo_physical_increment_bytes'],
                after_first_step=first,final_peak_reserved_bytes=complete['peak_reserved_bytes'],
                final_peak_allocated_bytes=complete['peak_allocated_bytes'],
                inactive_reserved_upper_bound_bytes=first['reserved_bytes']-first['allocated_bytes'],
                estimated_non_allocator_peak_delta_bytes=result['sampled_solo_physical_increment_bytes']-complete['peak_reserved_bytes'],
                post_first_step_sample_count=len(increments),
                post_first_step_physical_increment_min_bytes=min(increments) if increments else None,
                post_first_step_physical_increment_max_bytes=max(increments) if increments else None,
                receipts=[receipt(folder/name) for name in ['metadata.json','results.json',job+'.log','samples.jsonl']]))
        else:
            holds=[]
            for job in result.get('workers',{}):
                rec=rows(folder/(job+'.log'))
                for event in rec:
                    if event.get('event')=='first_step_ready': holds.append(dict(job=job,event=event))
            capacity=meta['resources_before']['gpu_free_bytes']-meta['gpu_floor_bytes']
            demand=meta['requested_demand_bytes_each']
            paired.append(dict(run_id=folder.name,width=meta['width'],seed=meta['seed'],policy=meta['policy'],
                source_status=result['status'],safety_capacity_bytes=capacity,static_two_solo_demand_bytes=2*demand,
                static_excess_over_safe_capacity_bytes=2*demand-capacity,first_step_holds=holds,
                preflight=meta['preflight'],receipts=[receipt(folder/name) for name in ['metadata.json','results.json']]))
    bounds=[]
    for item in paired:
        if item['policy']!='native-concurrent':continue
        refs=[r for r in solo if r['width']==item['width'] and r['seed'] in [item['seed'],item['seed']+1]]
        if len(refs)!=2:continue
        a,b=sorted(refs,key=lambda x:x['seed']);capacity=item['safety_capacity_bytes']
        held_estimate=a['after_first_step']['reserved_bytes']+max(0,a['estimated_non_allocator_peak_delta_bytes'])
        # This is only an optimistic counterfactual: inactive allocator bytes
        # can include split/inactive fragments which empty_cache cannot release.
        optimistic_held=held_estimate-a['inactive_reserved_upper_bound_bytes']
        bounds.append(dict(run_id=item['run_id'],width=item['width'],seed=item['seed'],safety_capacity_bytes=capacity,
            held_A_reserved_plus_observed_nonallocator_delta_bytes=held_estimate,
            second_B_solo_peak_increment_bytes=b['physical_solo_peak_increment_bytes'],
            estimated_unchanged_worker_margin_bytes=capacity-held_estimate-b['physical_solo_peak_increment_bytes'],
            optimistic_full_inactive_cache_release_margin_bytes=capacity-optimistic_held-b['physical_solo_peak_increment_bytes'],
            scope='Estimates from separately sampled global solo traces, not observed concurrent physical usage. Optimistic cache release is not measured or guaranteed.'))
    return dict(schema='native-admission-conservatism-audit-v1',solo=solo,paired=paired,counterfactual_bounds=bounds,
        conclusions=['Static sum-solo-peak refusal is conservative admission, not measured OOM.',
                     'First-step reserved bytes retain allocator cache; allocated logical live bytes are smaller.',
                     'Post-first-step global samples may include desktop/external GPU variation; they are not isolated per-process residency.',
                     'Do not label a Nixie completion vs static refusal as hard physical capacity benefit.',
                     'Cache trimming, if tested, requires explicit separate worker/cohort and same-workload numerical references; no such GPU run is performed by this audit.'])


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__);parser.add_argument('--root',required=True,type=Path)
    parser.add_argument('--output',required=True,type=Path);args=parser.parse_args();report=audit(args.root)
    with args.output.open('x') as handle:json.dump(report,handle,indent=2)
    for width in sorted({r['width'] for r in report['solo']}):
        solo=[r for r in report['solo'] if r['width']==width]; bounds=[r for r in report['counterfactual_bounds'] if r['width']==width]
        print(json.dumps(dict(width=width,first_step_reserved=sorted({r['after_first_step']['reserved_bytes'] for r in solo}),
            first_step_allocated=sorted({r['after_first_step']['allocated_bytes'] for r in solo}),
            unchanged_margin=[r['estimated_unchanged_worker_margin_bytes'] for r in bounds],
            optimistic_cache_released_margin=[r['optimistic_full_inactive_cache_release_margin_bytes'] for r in bounds])))
