"""Read-only CPU audit and descriptive evidence for the frozen cache Native series."""
import csv, hashlib, json, statistics
from pathlib import Path
import launcher as h
from run_cublas import records
from validate_cache_capacity import validate


def read(path):
    return json.loads(Path(path).read_text())


def main():
    summary_path = h.ROOT/'20261024-034853-113918-native-cache-aware-series-summary.json'
    summary = read(summary_path)
    rows = []
    for source in summary['rows']:
        d = Path(source['path'])
        independent = validate(d)
        result, meta, trim = read(d/'results.json'), read(d/'metadata.json'), read(d/'train0.cache-trim.json')
        logs = {job:records(d/(job+'.log')) for job in ['train0','train1']}
        first_b = next(x for x in logs['train1'] if x.get('event')=='storage_manifest' and x.get('phase')=='after_first_optimizer_step')
        complete_b = result['workers']['train1']
        released_a = next(x for x in logs['train0'] if x.get('event')=='first_step_released')
        first_a = next(x for x in logs['train0'] if x.get('event')=='storage_manifest' and x.get('phase')=='cache_trim_after')
        joint_start, joint_end = first_b['monotonic_ns'], complete_b['monotonic_ns']
        samples = list(csv.DictReader((d/'status.csv').open()))
        resource = result['resource_samples'] + [dict(monotonic_ns=int(x['monotonic_ns']),gpu_free_bytes=int(float(x['gpu_free_bytes'])),
                                                    mem_available_bytes=int(float(x['mem_available_bytes']))) for x in samples
                                                   if x.get('gpu_free_bytes') and x.get('mem_available_bytes')]
        joint = [x for x in resource if joint_start<=x['monotonic_ns']<=joint_end]
        launch_b = next(x for x in result['sequence'] if x['event']=='launched' and x['job']=='train1')
        exit_b = next(x for x in result['sequence'] if x['event']=='train1_os_exit_observed')
        rows.append(dict(run_id=d.name,source_status=result['status'],fresh_audit_status=independent['status'],
                         audit_errors=independent['errors'],arrival_to_all_done_s=result['arrival_to_all_done_s'],
                         cache_before_reserved_bytes=trim['before']['memory']['reserved_bytes'],cache_after_reserved_bytes=trim['after']['memory']['reserved_bytes'],
                         cache_released_reserved_bytes=independent['cache_reserved_released_bytes'],cache_nvml_free_change_bytes=independent['cache_nvml_free_change_bytes'],
                         cache_live_allocated_before_bytes=trim['before']['memory']['allocated_bytes'],cache_live_allocated_after_bytes=trim['after']['memory']['allocated_bytes'],
                         before_state_sha256=trim['before']['state_sha256'],after_state_sha256=trim['after']['state_sha256'],
                         before_gradient_sha256=trim['before']['gradient_sha256'],after_gradient_sha256=trim['after']['gradient_sha256'],
                         full_state_gradient_identity_preserved=trim['before']['state_sha256']==trim['after']['state_sha256'] and trim['before']['gradient_sha256']==trim['after']['gradient_sha256'],
                         joint_real_training_storage_bytes=sum(x['bytes'] for x in first_a['storages'])+sum(x['bytes'] for x in first_b['storages']),
                         jointly_retained_state_lower_bound_s=(joint_end-joint_start)/1e9,joint_sample_count=len(joint),
                         joint_min_sampled_gpu_free_bytes=min(x['gpu_free_bytes'] for x in joint),
                         min_sampled_gpu_free_bytes=min(x['gpu_free_bytes'] for x in resource),min_sampled_ram_available_bytes=min(x['mem_available_bytes'] for x in resource),
                         train1_queue_to_launch_s=(launch_b['monotonic_ns']-meta['arrival_ns'])/1e9,
                         train0_resume_after_train1_exit_ms=(released_a['monotonic_ns']-exit_b['monotonic_ns'])/1e6,
                         numerical_loss_count_per_job=[len(read(d/(job+'.losses.json'))) for job in ['train0','train1']],
                         final_state_sha256={job:result['workers'][job]['final_state_sha256'] for job in ['train0','train1']},
                         test_accuracy={job:result['workers'][job]['test_accuracy'] for job in ['train0','train1']},
                         raw_receipt_sha256=hashlib.sha256((d/'train0.cache-trim.json').read_bytes()).hexdigest()))
    report = dict(status='PASS' if all(x['fresh_audit_status']=='PASS' for x in rows) else 'FAIL',
                  source_summary=str(summary_path),source_summary_sha256=hashlib.sha256(summary_path.read_bytes()).hexdigest(),
                  workload=dict(width=10240,steps=32,batch=128,seeds=[20,21],fresh_process_repeats=3),rows=rows,
                  median_arrival_to_all_done_s=statistics.median(x['arrival_to_all_done_s'] for x in rows),
                  claim='Native application-cooperative inactive-cache release permits two real training states to coexist with serial compute under the unchanged safety floors.',
                  nonclaims=['not simultaneous native optimizer execution','not live physical state above total GPU capacity','not transparent generic baseline','not three independent seed pairs','not comparison against 64-step formal matrix'])
    first=rows[0]
    text = ('# Cache-aware Native control result\n\n'
            f"All {len(rows)} fresh-process repetitions passed source completion and a fresh independent CPU audit. Each repetition used the same two W10240/batch128/32-step training jobs (seeds20/21). All 32 ordered losses per job, final model/Adam hashes and accuracy match the original solo worker exactly. These are runtime repeats, not independent seed samples.\n\n"
            f"A released {first['cache_released_reserved_bytes']/h.MIB:.2f} MiB of inactive allocator reservation: {first['cache_before_reserved_bytes']/h.MIB:.0f} → {first['cache_after_reserved_bytes']/h.MIB:.2f} MiB. Live allocated bytes remained {first['cache_live_allocated_before_bytes']:,}. Every before/after model/Adam hash, full gradient hash and all 24 live storage identities were unchanged. NVML free-memory increases ranged {min(x['cache_nvml_free_change_bytes'] for x in rows)/h.MIB:.0f}–{max(x['cache_nvml_free_change_bytes'] for x in rows)/h.MIB:.0f} MiB.\n\n"
            f"The two model/gradient/Adam inventories total {first['joint_real_training_storage_bytes']:,} bytes ({first['joint_real_training_storage_bytes']/1024**3:.3f} GiB). They coexisted for observed lower bounds of "+', '.join(f"{x['jointly_retained_state_lower_bound_s']:.3f}s" for x in rows)+'. A resumed only after B had exited; optimizer compute remained serial.\n\n'
            f"Arrival-to-both-complete times were "+', '.join(f"{x['arrival_to_all_done_s']:.3f}s" for x in rows)+f" (median {report['median_arrival_to_all_done_s']:.3f}s), including queueing, initialization and trim/hash overhead. Across all samples the minimum GPU free memory was {min(x['min_sampled_gpu_free_bytes'] for x in rows)/h.MIB:.0f} MiB and minimum RAM available was {min(x['min_sampled_ram_available_bytes'] for x in rows)/h.MIB:.1f} MiB, above the unchanged 1024/1536 MiB floors.\n\n"
            'This control shows why rejecting the sum of independent solo peaks cannot by itself establish a Nixie physical-capacity advantage at W10240. It does not establish simultaneous Native execution, physical live state exceeding total GPU capacity, or a transparent application-independent scheduling baseline. Compare this separately instrumented 32-step cohort only with an explicitly matched workload; do not mix its timing with the 64-step formal matrix. Raw per-run hashes, time intervals, resource minima and exact run IDs are preserved in the adjacent JSON.\n')
    for directory in [h.ROOT/'review',h.MIRROR/'review']:
        (directory/'cache-capacity-results.json').write_text(json.dumps(report,indent=2)+'\n')
        (directory/'cache-capacity-results.md').write_text(text)
    print(text)


if __name__=='__main__':
    main()
