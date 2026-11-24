"""Explicit diagnostic migration, never labelled natural budget pressure."""
from launcher import *
from sampler import parse_status


def wait_markers(folder,tasks,processes):
    deadline=time.monotonic()+35
    while not all((folder/f'hold{task}.json').exists() for task in tasks):
        if any(p.poll() is not None for p in processes):raise RuntimeError('Workload exited before HOLD')
        if time.monotonic()>deadline:raise TimeoutError('HOLD marker timeout')
        time.sleep(.05)


def snapshot(folder,label):
    command(folder,label+'-status',[NIXIE,'status','-v'])
    _,text=command(folder,label+'-processes',[NIXIE,'status','process','--json'])
    return json.loads(text)


def gpu_bytes(process):
    return sum(int(a['on_gpu_size']) for a in process['allocations'])


def structured_events(path):
    records=[]
    for line in path.read_text().splitlines():
        if 'NIXIE_EVENT ' in line:
            records.append(json.loads(line.split('NIXIE_EVENT ',1)[1]))
    return records


def control(folder,label,pid,source,destination,size='256m'):
    resources()
    op=f'{pid}:{source}->{destination}={size}'
    begin=time.monotonic_ns();wall=time.time_ns()
    rc,text=command(folder,label+'-prefetch',[NIXIE,'prefetch',op],timeout=12,required=False)
    with (folder/'control-events.jsonl').open('a') as f:
        f.write(json.dumps(dict(run_id=folder.name,event_type='prefetch_control_roundtrip',
             timestamp_ns=wall,monotonic_ns=begin,duration_ns=time.monotonic_ns()-begin,
             pid=pid,source=source,destination=destination,requested_size=size,
             command_exit_code=rc,success=None,
             note='CLI exit 0 does not establish daemon operation success'))+'\n')
    if rc:raise RuntimeError(f'Prefetch CLI failed: {op}')


def actions_for(tasks,negative=False,backend_roundtrip=True,full_residency=False):
    def actions(folder,processes,result):
        wait_markers(folder,tasks,processes)
        deadline=time.monotonic()+8
        while True:
            before=snapshot(folder,'before')
            if all(p['state']!='Active' for p in before):break
            if time.monotonic()>deadline:raise TimeoutError('Target did not become idle')
            time.sleep(.2)
        pid=json.loads((folder/f'ready{tasks[0]}.json').read_text())['pid']
        initial=gpu_bytes(next(p for p in before if p['pid']==pid))
        control(folder,'d2h',pid,'gpu','shm',str(initial) if full_residency else '32m')
        moved_snapshot=snapshot(folder,'after-d2h')
        remaining=gpu_bytes(next(p for p in moved_snapshot if p['pid']==pid))
        moved=initial-remaining
        result['diagnostic']=dict(mode='DEFAULT_REJECTION' if negative else 'DIAGNOSTIC_FORCED',
                                  pid=pid,gpu_before=initial,gpu_after_evict=remaining,evicted_bytes=moved)
        if negative:
            if moved!=0:raise RuntimeError('Default daemon unexpectedly accepted GPU-source prefetch')
            (folder/'release').touch()
            result['diagnostic']['expected_rejection_observed']=True
            return
        if not 0<moved<=256*MIB:raise RuntimeError('No bounded positive GPU eviction verified')
        if full_residency and remaining!=0:
            raise RuntimeError('Full-residency test left GPU buffers resident')
        result['diagnostic']['all_tracked_buffers_evicted']=full_residency and remaining==0
        time.sleep(.6)
        if backend_roundtrip:
            control(folder,'shm-to-host',pid,'shm','hostmem')
            snapshot(folder,'after-host')
            tiers=parse_status((folder/'after-host-status.log').read_text())
            if not tiers['hostmem'] or tiers['hostmem']['used_bytes']<=0:
                raise RuntimeError('No positive HostMem residency after SHM->HostMem request')
            time.sleep(.6)
            control(folder,'host-to-shm',pid,'hostmem','shm')
            snapshot(folder,'after-shm')
            tiers=parse_status((folder/'after-shm-status.log').read_text())
            if not tiers['shm'] or tiers['shm']['used_bytes']<=0 or tiers['hostmem']['used_bytes']!=0:
                raise RuntimeError('HostMem->SHM residency transition not verified')
            time.sleep(.6)
        control(folder,'h2d',pid,'shm','gpu',str(moved))
        restored=snapshot(folder,'after-restore')
        actual=gpu_bytes(next(p for p in restored if p['pid']==pid))
        if actual!=initial:raise RuntimeError(f'Restore incomplete {actual} != {initial}; HOLD not released')
        metadata=json.loads((folder/'metadata.json').read_text())
        ends=[e for e in structured_events(Path(metadata['daemon']['trace_path']))
              if e.get('event_type')=='migration_end' and e.get('pid')==pid
              and e.get('monotonic_ns',0)>=result['go_monotonic_ns']]
        if not any(e.get('source')=='shm' and e.get('destination')=='gpu'
                   and e.get('success') is True and (e.get('bytes') or 0)>0 for e in ends):
            raise RuntimeError('No positive successful H2D event; HOLD not released')
        result['diagnostic']['gpu_after_restore']=actual
        result['diagnostic']['residency_roundtrip_verified']=True
        time.sleep(.5)
        (folder/'release').touch()
    return actions


def case(name,tasks=(1,),negative=False,pattern='few-large',repeat=1,full_residency=False):
    for index in range(repeat):
        path,result=run_case(name+f'-r{index+1}',tasks=tasks,mode='allocation',wss=128,
            seconds=2,hold=0,interval=.25,pattern=pattern,hold_until_release=True,
            actions=actions_for(tasks,negative,full_residency=full_residency),block_mib=16)
        if result['status']!='PASS':raise RuntimeError('Migration diagnostic failed, stopped: '+str(path))
        if negative:
            rejected='Cannot prefetch from GPU buffers' in ((path/'daemon.trace.log').read_text()+(path/'daemon.stdout.log').read_text())
            result['diagnostic']['exact_default_rejection_logged']=rejected
            if not rejected:
                result['status']='FAIL'
                result['errors'].append('Expected default rejection log missing')
        else:
            parsed=json.loads((path/'parser-summary.json').read_text())
            ends=[e for e in structured_events(path/'daemon.trace.log') if e.get('event_type')=='migration_end']
            observed={(e.get('source'),e.get('destination')) for e in ends
                      if e.get('success') is True and (e.get('bytes') or 0)>0}
            required={('gpu','shm'),('shm','hostmem'),('hostmem','shm'),('shm','gpu')}
            verified=required.issubset(observed) and not any(e.get('success') is False for e in ends)
            result['diagnostic']['all_four_direction_events_verified']=verified
            if not verified:
                result['status']='FAIL'
                result['errors'].append('Missing successful direction or failed copy event')
            # Detailed event criteria are independently aggregated by analyze.py.
            result['diagnostic']['parser_summary_file']=str(path/'parser-summary.json')
        save_json(path/'results.json',result)
        mirror(path)
        if result['status']!='PASS':raise RuntimeError('Diagnostic evidence gate failed: '+str(path))


if __name__=='__main__':
    # Verify default rejection first, keeping the 512m/256m configuration constant.
    start_daemon(shmem='512m')
    case('default-GPU-source-rejection',negative=True)
    start_daemon(shmem='512m',diagnostic=True,event_trace=True)
    case('diagnostic-migration-single',repeat=3)
    case('diagnostic-migration-dual',tasks=(1,2))
    # Equal WSS comparison is trace acquisition only, not an optimization claim.
    case('diagnostic-migration-many-small',pattern='many-small',repeat=3)
    print('DIAGNOSTIC_MIGRATION_CASES_COMPLETE',flush=True)
