"""Read-only, CPU-only ELF evidence for isolated MPS controller."""
import hashlib,json,re,subprocess
from pathlib import Path

base=Path('/home/biubiu/nixie-experiments/wsl-completion-20261024')
folder=base/'mps-static-audit';folder.mkdir(exist_ok=True)
exe=base/'tools/mps/bin/nvidia-cuda-mps-control'
raw=subprocess.check_output(['objdump','-d','-Mintel',str(exe)],text=True)
(folder/'control-disassembly.txt').write_text(raw)
lines=raw.splitlines();matches=[]
for i,line in enumerate(lines):
    if re.search(r'\b(?:mov|cmp)\b.*\b0x21\b',line):
        matches.append('\n'.join(lines[max(0,i-12):i+13]))
(folder/'exit33-candidates.txt').write_text('\n\n'.join(matches)+'\n')
strings=subprocess.check_output(['strings','-tx',str(exe)],text=True)
(folder/'control-strings-offsets.txt').write_text(strings)
dynamic=subprocess.check_output(['readelf','-d',str(exe)],text=True)
(folder/'control-dynamic.txt').write_text(dynamic)
receipt={'executable':str(exe),'sha256':hashlib.sha256(exe.read_bytes()).hexdigest(),
    'exit33_candidates':len(matches),'gpu_actions':False,'note':'Static evidence cannot identify which branch executed.'}
(folder/'receipt.json').write_text(json.dumps(receipt,indent=2)+'\n')
print(json.dumps(receipt))
