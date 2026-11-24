"""Independent negative fixture; deliberately never reports a positive E3 run.

Owns a fresh controller process and delegates guarded startup/cleanup to
e3_local_case. It changes no core source and no positive-controller file.
"""
import argparse
import copy
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import time

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import e3_local_case as positive

FAULTS = ['default-off', 'wrong-session', 'stale-pid', 'wrong-generation',
          'incomplete-inventory', 'skip-sequence', 'held-replay', 'fail-sync']


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--fault', choices=FAULTS, required=True)
    parser.add_argument('--root', type=Path, required=True)
    parser.add_argument('--repo', type=Path, required=True)
    parser.add_argument('--build-manifest', type=Path, required=True)
    parser.add_argument('--source-manifest', type=Path,
                        default=HERE/'core-bounded-source-review/source-manifest.json')
    parser.add_argument('--host-guard-dir', type=Path, required=True)
    args = parser.parse_args()
    original_run, original_popen = subprocess.run, subprocess.Popen
    original_save, original_start = positive.h.save_json, positive.h.start_daemon
    original_argv = sys.argv[:]
    observed = []
    outcome = dict(status='FAIL', kind='NEGATIVE_PROTOCOL_REGRESSION', fault=args.fault,
                   positive_E3_completed=False, no_GPU_overlap_claim=True)

    def save(path, value):
        if Path(path).name == 'design.json':
            value = copy.deepcopy(value)
            value.update(cohort='NEGATIVE_PROTOCOL_REGRESSION', phase='negative',
                         fault=args.fault, roundtrips=1, events=value['events'][:1],
                         positive_E3_completed=False,
                         negative_wrapper_sha256=hashlib.sha256(Path(__file__).read_bytes()).hexdigest())
        return original_save(path, value)

    def start(*values, **options):
        # Workers retain the explicit sealed-worker certification. Only the
        # daemon flag is absent in the default-off fixture.
        previous = positive.h.ENV.get('NIXIE_BOUNDED_EVICTION')
        if args.fault == 'default-off':
            positive.h.ENV.pop('NIXIE_BOUNDED_EVICTION', None)
        try:
            return original_start(*values, **options)
        finally:
            if previous is not None:
                positive.h.ENV['NIXIE_BOUNDED_EVICTION'] = previous

    def popen(argv, *values, **options):
        if (args.fault == 'fail-sync' and isinstance(argv, (list, tuple))
                and '--role' in argv and argv[argv.index('--role')+1] == 'B'):
            options['env'] = dict(options.get('env', os.environ), NIXIE_HYBRID_TEST_FAIL_SYNC='1')
        return original_popen(argv, *values, **options)

    def mutate(request):
        value = copy.deepcopy(request)
        if args.fault == 'wrong-session':
            value['session_id'] = 'wrong-'+value['session_id']
            value['operation_id'] = value['session_id']+'-'+str(value['sequence'])
        elif args.fault == 'stale-pid':
            value['victim']['starttime_ticks'] += 1
        elif args.fault == 'wrong-generation':
            value['expected_handles'][0]['generation'] += 1
        elif args.fault == 'incomplete-inventory':
            # Keep allowed total and per-handle upper bound; fail the actual
            # complete-inventory gate rather than a trivial byte-total gate.
            first = value['expected_handles'][0]
            value['expected_handles'] = [dict(first, bytes=value['expected_bytes'])]
        elif args.fault == 'skip-sequence':
            value['sequence'] = 2
            value['operation_id'] = value['session_id']+'-2'
        return value

    def run(argv, *values, **options):
        if not (isinstance(argv, (list, tuple)) and 'experiment-transfer' in argv):
            return original_run(argv, *values, **options)
        path = Path(argv[argv.index('--request')+1])
        request = json.loads(path.read_text())
        original_save(path.with_name(path.stem+'.original.json'), request)
        injecting = args.fault != 'held-replay' or request['action'] == 'restore'
        if args.fault == 'held-replay' and injecting:
            value = copy.deepcopy(observed[0]['request'])
        else:
            value = mutate(request) if injecting else request
        original_save(path, value)
        begun = time.monotonic_ns()
        answer = original_run(argv, *values, **options)
        ended = time.monotonic_ns()
        row = dict(request=value, path=str(path), start_ns=begun, end_ns=ended,
                   injected=injecting, exit_code=answer.returncode,
                   stdout=answer.stdout.decode(errors='replace'),
                   stderr=answer.stderr.decode(errors='replace'))
        observed.append(row)
        original_save(args.root/'negative-commands.json', observed)
        # For pre-stop rejections, prove ordinary work and complete state still
        # succeed. This happens before returning the actual nonzero CLI result
        # to the positive controller, which then records its expected abort.
        if injecting and answer.returncode != 0 and args.fault not in ('held-replay', 'fail-sync'):
            folder=args.root/'rounds'/'000'
            original_save(folder/'restore-done.json', dict(negative_rejection_continue=True,
                                                         monotonic_ns=time.monotonic_ns()))
            original_save(args.root/'A-stop.json', dict(monotonic_ns=time.monotonic_ns()))
            deadline=time.monotonic()+20
            while not all((args.root/role/'result.json').exists() for role in ('A','B')):
                if time.monotonic()>deadline:
                    row['post_rejection_state_error']='Workers did not verify state after rejection'
                    break
                time.sleep(.02)
            row['post_rejection_results']={role:json.loads((args.root/role/'result.json').read_text())
                for role in ('A','B') if (args.root/role/'result.json').exists()}
            # The delegated controller polls/reaps children while this command
            # thread runs. Wait through the result-write/actual-exit interval
            # so its cleanup cannot kill a successfully verified worker.
            exit_deadline=time.monotonic()+5
            worker_pids=[value['pid'] for value in row['post_rejection_results'].values()]
            while any(Path('/proc',str(pid)).exists() for pid in worker_pids):
                if time.monotonic()>exit_deadline:
                    row['post_rejection_exit_error']='Verified workers did not actually exit'
                    break
                time.sleep(.02)
            original_save(args.root/'negative-commands.json', observed)
        return answer

    try:
        subprocess.run, subprocess.Popen = run, popen
        positive.h.save_json, positive.h.start_daemon = save, start
        sys.argv=[str(HERE/'e3_local_case.py'),'--root',str(args.root),'--repo',str(args.repo),
                  '--build-manifest',str(args.build_manifest),'--source-manifest',str(args.source_manifest),
                  '--host-guard-dir',str(args.host_guard_dir),'--phase','pilot','--mode','control',
                  '--size-mib','16','--seed','20']
        positive_code = positive.main()
        outcome['delegated_expected_abort_exit_code'] = positive_code
        execution=json.loads((args.root/'completion.json').read_text())
        outcome['cleanup']=execution.get('cleanup')
        injected=[r for r in observed if r['injected']]
        if not injected:
            outcome.update(status='NOT_COVERED', reason='Endpoint not reached; initialization failure is not endpoint coverage')
        else:
            target=injected[-1]
            events,bad=positive.rows(args.root/'daemon.trace.log')
            command_events=[e for e in events if isinstance(e.get('monotonic_ns'),int)
                            and target['start_ns']<=e['monotonic_ns']<=target['end_ns']]
            later_events=[e for e in events if isinstance(e.get('monotonic_ns'),int)
                          and e['monotonic_ns']>=target['start_ns']]
            transfers=[e for e in command_events if e.get('event_type')=='bounded_transfer'
                       and e.get('session_id')==target['request']['session_id']
                       and e.get('operation_id')==target['request']['operation_id']]
            phase_failures=[e for e in transfers if e.get('phase')=='failure']
            stop_ack=[e for e in transfers if e.get('phase')=='stop_ack']
            migrations=[e for e in later_events if e.get('event_type') in ('migration_start','migration_end','bounded_migration_cycle')]
            resumes=[e for e in later_events if e.get('event_type')=='bounded_transfer' and e.get('phase')=='victim_resume']
            valid=(target['exit_code'] not in (0,124,125) and not bad and not migrations and not resumes
                   and execution.get('cleanup',{}).get('status')=='PASS')
            if args.fault=='default-off':
                valid=valid and 'disabled' in target['stderr'] and not transfers
            else:
                expected_reason={
                    'wrong-session':'requires matching session',
                    'stale-pid':'PID generation mismatch',
                    'wrong-generation':'exact whole-process inventory mismatch',
                    'incomplete-inventory':'exact whole-process inventory mismatch',
                    'skip-sequence':'operation sequence is stale or skipped',
                    'held-replay':'operation sequence is stale or skipped',
                    'fail-sync':'INJECTED_TEST: bounded synchronization failure'}[args.fault]
                valid=valid and any(expected_reason in str(e.get('extra',{}).get('error','')) for e in phase_failures)
            if args.fault not in ('held-replay','fail-sync'):
                valid=valid and not stop_ack and all(target.get('post_rejection_results',{}).get(role,{}).get('status')=='PASS' for role in ('A','B'))
                valid=valid and not target.get('post_rejection_exit_error') and all(execution.get('exit_codes',{}).get(role)==0 for role in ('A','B'))
            if args.fault=='held-replay':
                valid=valid and len(observed)==2 and observed[0]['exit_code']==0 and json.loads(observed[0]['stdout']).get('held') is True
            if args.fault=='fail-sync':
                sidecar,sidecar_bad=positive.rows(args.root/'B.log')
                rejected_sync=[e for e in sidecar if e.get('event_type')=='bounded_sidecar'
                               and e.get('operation_id')==target['request']['operation_id']
                               and e.get('phase')=='synchronized' and e.get('success') is False]
                valid=valid and not sidecar_bad and bool(rejected_sync)
            outcome.update(status='PASS' if valid else 'FAIL', expected_rejection=target,
                           command_event_counts=dict(failures=len(phase_failures),stop_acks=len(stop_ack),migrations=len(migrations),victim_resumes=len(resumes)),
                           scope='Negative command rejection only; deliberate controller abort and worker termination are not positive E3 results.')
    finally:
        subprocess.run, subprocess.Popen = original_run, original_popen
        positive.h.save_json, positive.h.start_daemon = original_save, original_start
        sys.argv=original_argv
    original_save(args.root/'negative-validation.json', outcome)
    positive.h.mirror(args.root)
    print(json.dumps(outcome),flush=True)
    return 0 if outcome['status']=='PASS' else 3 if outcome['status']=='NOT_COVERED' else 2


if __name__=='__main__':
    sys.exit(main())
