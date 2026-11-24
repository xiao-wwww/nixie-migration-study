"""New cohort for explicit SHM readiness, preserving previous hostfix failure."""
import json,sys
import launcher as h
from run_capacity import case
from run_capacity_hostfix_gates import start_bounded,restore
from validate_capacity import validate

if __name__=='__main__':
    design=dict(cohort='BACKEND_READY_REPAIR_GATE',widths=[10240,12288],steps=32,seeds=[20,21],
        shmem_mib=2048,hostmem_base_mib=256,hostmem_burst_mib=0,managed_mib=4096,
        boundary='Exact configured output/loss/model/Adam state plus live storage and ordered multi-tier readiness; not physical hard-OOM proof',
        failure_rule='Stop on first source/numerical/protocol/backend-order failure')
    h.save_json(h.ROOT/'capacity-backend-ready-gates-design.json',design);rows=[]
    try:
        for width in design['widths']:
            start_bounded()
            d,r=case(width,'nixie',2,'hybrid-backend-ready-gate',steps=32,fixed_priority='interactive')
            v=validate(d,h.ROOT/'capacity-runs',require_migration=True,min_accuracy=.8)
            h.save_json(d/'independent-capacity-validation.json',v)
            rc,_=h.command(d,'backend-order-check',[sys.executable,str(h.SCRIPTS/'validate_backend_order.py'),
                str(d/'daemon.trace.log'),'--output',str(d/'backend-order-validation.json')],required=False,timeout=60)
            b=json.loads((d/'backend-order-validation.json').read_text());h.mirror(d)
            row=dict(path=str(d),width=width,status=r['status'],validation_status=v['status'],backend_order_status=b['status'])
            rows.append(row);h.save_json(h.ROOT/'capacity-backend-ready-gates-summary.json',rows)
            print('BACKEND_READY_GATE '+json.dumps(row),flush=True)
            if v['status']!='PASS' or rc:break
    finally:restore()
