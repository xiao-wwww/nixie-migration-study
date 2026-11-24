"""CPU-only check against already collected evidence; originals read-only."""
import importlib.util,json,sys
from pathlib import Path
from analyze_cupti_overlap import analyze

base=Path('/home/biubiu/nixie-experiments/wsl-completion-20261024')
folder=base/'cupti-analysis-cpu-positive';folder.mkdir(exist_ok=False)
(folder/'task1').symlink_to(base/'cupti-runs/20261024-0304-native13',target_is_directory=True)
(folder/'metadata.json').write_text(json.dumps(dict(backend='native',mode='dual-stream',exit_codes={'1':0},note='CPU reanalysis of existing record; no GPU execution')))
r=analyze(folder)
assert r['data_status']=='VALID_CUPTI_ACTIVITY_AND_DEVICE_SAMPLES',r
assert r['kernel_count']==8 and r['cupti_activity_envelope_overlap_ns']>0
assert r['actual_simultaneous_sm_execution']=='UNKNOWN'
print(json.dumps({k:v for k,v in r.items() if k not in ['kernels','per_process']}))
