"""Independent confirmation after CPU-only dependency setup has ended."""
import json,random,hashlib
from pathlib import Path
from run_hybrid import start,case,h,DESIGN
DESIGN['cohort']='gap-g1-clean-confirmation-v1'
baseline=json.loads((h.ROOT/'build-manifest.json').read_text())
assert {p.name:hashlib.sha256(p.read_bytes()).hexdigest() for p in (Path(h.NIXIE),h.REPO/'target/release/libnixiesidecar.so')}==baseline['binary_sha256']
configs=[]
for sleep in (0,5):
    configs.append(dict(policy='native',sleep_ms=sleep,cap_mib=None,permit_limit=None))
    for cap in (288,512):
        for limit in (1,2):configs.append(dict(policy='temporal' if limit==1 else 'hybrid',sleep_ms=sleep,cap_mib=cap,permit_limit=limit))
rng=random.Random(20261024);order=[]
for repeat in range(1,4):
    shuffled=configs.copy();rng.shuffle(shuffled);order.extend(dict(c,repeat=repeat) for c in shuffled)
cfg=h.ROOT/'configs/attribution-clean-design.json'
h.save_json(cfg,dict(cohort=DESIGN['cohort'],status='PREREGISTERED_BEFORE_RUN',order=order,randomization_seed=20261024,
    source='Unmodified v3',quantum_ms=250,reason='Screening overlapped isolated CPU dependency setup; retain screening and confirm separately',
    fixed_work_iterations_each=500,tasks=3,wss_mib_each=96,block_mib=16,physical_pressure=False,device_kernel_overlap='UNMEASURED'))
h.mirror(cfg.parent)
try:
    for c in order:
        policy=c['policy'];cap=c['cap_mib'];sleep=c['sleep_ms'];limit=c['permit_limit']
        start(cap,limit==2)
        folder,result=case(f'g1clean-{policy}-cap{cap or "native"}-sleep{sleep}-r{c["repeat"]}',cap=cap,hybrid=limit==2,
            backend='native' if policy=='native' else 'nixie',tasks=(1,2,3),iterations=500,wss=96,poll_ms=sleep,repeat=c['repeat'],require_migration=cap==288)
        meta=json.loads((folder/'metadata.json').read_text());meta.update(gap_gate='G1',gap_factor_config=c,
            gap_cohort=DESIGN['cohort'],budget_enforced=policy!='native',managed_budget_only=True,physical_pressure_experiment=False)
        h.save_json(folder/'metadata.json',meta);h.mirror(folder)
finally:start(None,False,False)
print('ATTRIBUTION_CLEAN_PASS cases='+str(len(order)),flush=True)
