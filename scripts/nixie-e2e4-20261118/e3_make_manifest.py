"""Freeze E3 case/reference mapping and event order without any GPU activity."""
import argparse
import hashlib
import json
from pathlib import Path


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output',type=Path,required=True)
    parser.add_argument('--batch-name',required=True)
    parser.add_argument('--phase',choices=['pilot','formal'],required=True)
    parser.add_argument('--mirror-base',type=Path,default=Path(__file__).resolve().parent)
    args=parser.parse_args()
    if args.output.exists():raise RuntimeError('A new manifest path is required')
    if not args.batch_name or any(c not in 'abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789-_' for c in args.batch_name):raise ValueError('Unsafe batch name')
    cases=[]
    for seed in ([20] if args.phase=='pilot' else [20,21,22]):
        for size in [16,256]:
            count=2 if args.phase=='pilot' else 100 if size==16 else 10
            events=[dict(round_id=i,planned_pause='idle' if i%2==0 else 'inflight') for i in range(count)]
            ref_id=f's{seed}-m{size}-control'
            for mode in ['control','local']:
                case_id=f's{seed}-m{size}-{mode}';root_name=f'resume-{args.batch_name}-{case_id}'
                cases.append(dict(case_id=case_id,phase=args.phase,mode=mode,size_mib=size,seed=seed,
                    roundtrips=count,root=str(args.mirror_base/root_name),linux_root='/home/biubiu/nixie-experiments/'+root_name,
                    reference_case_id=ref_id if mode=='local' else None,events=events))
    here=Path(__file__).resolve().parent
    manifest=dict(schema='e3-batch-v1',phase=args.phase,batch_name=args.batch_name,cases=cases,
        progress_policy='per_size_seed_pause_direction_at_least_one_v1',planned_cases=len(cases),
        planned_local_roundtrips=sum(c['roundtrips'] for c in cases if c['mode']=='local'),
        planned_local_direction_windows=2*sum(c['roundtrips'] for c in cases if c['mode']=='local'),
        script_sha256={name:hashlib.sha256((here/name).read_bytes()).hexdigest() for name in ['e3e4_worker.py','e3_local_case.py','e3_independent_checker.py']},
        condition='Independent A/B default streams, one submitting thread per worker; no-copy controls use the same B pause and resume-compute sequence.',
        gate='All 330 formal local roundtrips require correctness/protocol PASS. For each size/seed/actually matched planned idle-or-inflight/direction stratum, require at least one complete checksum-validated A launch-to-sync interval inside a positive-byte copy RPC. Preserve all 660 direction observations, including uncovered ones.',
        stop_rule='No retries or event substitutions. Any execution/resource/access/protocol/cleanup failure stops; scene-only missing evidence stays visible and cannot be turned into safety PASS or full E3 PASS.',
        e4_scope='The current weak A probes are not E4 saturation workloads or latency cohorts; E4 needs a separate fixed-arrival/request-count declaration and calibrated wider-grid kernels.')
    args.output.parent.mkdir(parents=True,exist_ok=True)
    args.output.write_text(json.dumps(manifest,indent=2)+'\n')
    print(json.dumps(dict(path=str(args.output),planned_cases=len(cases),sha256=hashlib.sha256(args.output.read_bytes()).hexdigest())))


if __name__=='__main__':main()
