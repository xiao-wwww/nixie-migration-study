"""Capture one frozen-build pilot; do not promote it before independent checks."""
import json
import launcher as h
from run_capacity import case
from run_capacity_hostfix_gates import start_bounded,restore

if __name__=='__main__':
    identifier=h.stamp()+'-terminal-runtime-pilot'
    h.save_json(h.ROOT/(identifier+'-design.json'),dict(width=10240,steps=32,seeds=[20,21],
        phase='RAW_CAPTURE_ONLY',purpose='Validate frozen dead-owner cancellation build; independent gates required before escalation',
        resources=dict(managed_mib=4096,shmem_mib=2048,hostmem_base_mib=256,hostmem_burst_mib=0)))
    try:
        start_bounded()
        folder,result=case(10240,'nixie',2,'hybrid-terminal-runtime-pilot',steps=32,fixed_priority='interactive')
        h.save_json(h.ROOT/(identifier+'-summary.json'),dict(path=str(folder),source_status=result['status'],independent_status='PENDING'))
        print('RAW_TERMINAL_PILOT '+json.dumps(dict(path=str(folder),source_status=result['status'])),flush=True)
    finally:restore()
