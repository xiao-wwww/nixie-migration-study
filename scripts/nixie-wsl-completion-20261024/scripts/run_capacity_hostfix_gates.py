"""Post-repair bounded live-state migration gates, not a performance cohort."""
import json
import launcher as h
import run_hybrid as hybrid
from run_capacity import case,start_runtime
from validate_capacity import validate

def start_bounded(cap=4096,limit=2,quantum=250,shmem='2048m'):
    h.ENV['NIXIE_HOSTMEM_BURST_MIB']='0'
    cfg=start_runtime(cap,limit,quantum,shmem)
    cfg.update(hostmem_base_bytes=256*h.MIB,hostmem_burst_bytes=0,hostmem_effective_bytes=256*h.MIB,
               hostmem_burst_override='0')
    h.save_json(h.ROOT/'current-daemon.json',cfg)
    return cfg

def restore():
    h.ENV.pop('NIXIE_HOSTMEM_BURST_MIB',None)
    return hybrid.start(None,False,False)

if __name__=='__main__':
    design=dict(cohort='HOSTMEM_STORAGE_REPAIR_GATE',widths=[10240,12288],steps=32,seeds=[20,21],
        shmem_mib=2048,hostmem_base_mib=256,hostmem_burst_mib=0,managed_mib=4096,
        gpu_floor_mib=1024,ram_floor_mib=1536,
        boundary='Exact all-loss/model/gradient/Adam comparison and migration protocol; not physical hard-OOM or performance proof',
        failure_rule='Stop escalation on first failure; preserve original failed resource attempts')
    h.save_json(h.ROOT/'capacity-hostfix-gates-design.json',design);rows=[]
    try:
        for width in design['widths']:
            start_bounded()
            d,r=case(width,'nixie',2,'hybrid-hostfix-gate',steps=32)
            report=validate(d,h.ROOT/'capacity-runs',require_migration=True,min_accuracy=.8)
            h.save_json(d/'independent-capacity-validation.json',report);h.mirror(d)
            row=dict(path=str(d),width=width,status=r['status'],validation_status=report['status'])
            rows.append(row);h.save_json(h.ROOT/'capacity-hostfix-gates-summary.json',rows)
            print('HOSTFIX_GATE '+json.dumps(row),flush=True)
            if report['status']!='PASS':break
    finally:restore()
