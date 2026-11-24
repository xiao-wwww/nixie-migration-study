"""New bounded cohort; preserves earlier ready-gate terminal DMA failure."""
import argparse,json
import launcher as h
from run_capacity import case
from run_capacity_hostfix_gates import start_bounded,restore
from validate_capacity import validate
from backend_order_gate import run as backend_order_gate

if __name__=='__main__':
    parser=argparse.ArgumentParser();parser.add_argument('--widths',type=int,nargs='+',default=[10240,12288])
    args=parser.parse_args();assert all(w in [10240,12288] for w in args.widths)
    identifier=h.stamp()+'-terminal-d2h-gates'
    design=dict(cohort='TERMINAL_D2H_OS_DEATH_GATE',widths=args.widths,steps=32,seeds=[20,21],
        shmem_mib=2048,hostmem_base_mib=256,hostmem_burst_mib=0,managed_mib=4096,
        boundary='Independent exact output/loss/model/Adam state, readiness order and OS-confirmed no-copy cancellation; no hard-OOM claim',
        failure_rule='Stop on first source/numerical/protocol/backend-order failure')
    h.save_json(h.ROOT/(identifier+'-design.json'),design);rows=[]
    try:
        for width in design['widths']:
            start_bounded()
            d,r=case(width,'nixie',2,'hybrid-terminal-d2h-gate',steps=32,fixed_priority='interactive')
            v=validate(d,h.ROOT/'capacity-runs',require_migration=True,min_accuracy=.8)
            h.save_json(d/'independent-capacity-validation.json',v)
            b=backend_order_gate(d);h.save_json(d/'backend-order-gate.json',b);h.mirror(d)
            row=dict(path=str(d),width=width,status=r['status'],validation_status=v['status'],
                     backend_order_status=b['status'],backend_order_gate_pass=b['gate_pass'])
            rows.append(row);h.save_json(h.ROOT/(identifier+'-summary.json'),rows)
            print('TERMINAL_D2H_GATE '+json.dumps(row),flush=True)
            if r['status']!='PASS' or v['status']!='PASS' or not b['gate_pass']:break
    finally:restore()
