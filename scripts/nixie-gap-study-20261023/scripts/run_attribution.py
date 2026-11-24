"""G1 preregistered screening factorial on the unchanged v3 binaries."""
import json,random,shutil
from pathlib import Path
from run_hybrid import start,case,h,DESIGN
root=h.ROOT;root.mkdir(parents=True,exist_ok=True)
source=Path('/home/biubiu/nixie-experiments/hybrid-20261023-sealed/build-manifest.json')
shutil.copy2(source,root/'build-manifest.json')
baseline=json.loads(source.read_text())
assert {p.name:h.hashlib.sha256(p.read_bytes()).hexdigest() for p in (Path(h.NIXIE),h.REPO/'target/release/libnixiesidecar.so')}==baseline['binary_sha256']
configs=[]
for sleep in (0,5):
    configs.append(dict(policy='native',sleep_ms=sleep,cap_mib=None,permit_limit=None))
    for cap in (288,512):
        for limit in (1,2):configs.append(dict(policy='temporal' if limit==1 else 'hybrid',sleep_ms=sleep,cap_mib=cap,permit_limit=limit))
order=[];rng=random.Random(20261023)
for repeat in range(1,4):
    shuffled=configs.copy();rng.shuffle(shuffled)
    order.extend(dict(config,repeat=repeat) for config in shuffled)
configdir=root/'configs';configdir.mkdir(exist_ok=True)
record=dict(schema_version='gap-g1-design-v1',status='PREREGISTERED_BEFORE_RUN',date_timezone='2026-10-23 Asia/Shanghai',cohort=DESIGN['cohort'],source='Unmodified Research C v3 binary and source',source_manifest=baseline,iterations=500,tasks=[1,2,3],logical_wss_mib_each=96,block_mib=16,quantum_ms=250,repeat_count=3,randomization_seed=20261023,order=order,physical_free_stop_mib=1024,independence='Independent process restarts per repetition; no arrival-seed claim',scope='Screening causal-factor comparison, not real application/physical-pressure evidence; native uncapped',device_activity='Separate diagnostic cohort, never inferred from permits')
h.save_json(configdir/'attribution-design.json',record);h.mirror(configdir)
for config in order:
    policy=config['policy'];cap=config['cap_mib'];limit=config['permit_limit'];sleep=config['sleep_ms'];repeat=config['repeat']
    print('FACTOR_START '+json.dumps(config),flush=True)
    start(cap,limit==2)
    folder,result=case(f'g1-{policy}-cap{cap or "native"}-sleep{sleep}-r{repeat}',cap=cap,hybrid=limit==2,backend='native' if policy=='native' else 'nixie',tasks=(1,2,3),iterations=500,wss=96,poll_ms=sleep,repeat=repeat,require_migration=cap==288)
    meta=json.loads((folder/'metadata.json').read_text())
    meta.update(gap_gate='G1',gap_factor_config=config,budget_enforced=policy!='native',managed_budget_only=True,physical_pressure_experiment=False)
    h.save_json(folder/'metadata.json',meta);h.mirror(folder)
start(None,False,False)
print('ATTRIBUTION_SCREEN_PASS cases='+str(len(order)),flush=True)
