import hashlib,json,subprocess,sys,time
from pathlib import Path
s=Path(__file__).parent;r=s.parent/'review';stamp=time.strftime('%Y%m%d-%H%M%S',time.gmtime())
tests=['test_storage_terminal','test_app_storage_validator','test_validate_terminal_d2h','test_validate_capacity','test_mixed_capacity']
command=[sys.executable,'-m','unittest',*tests,'-v']
p=subprocess.run(command,cwd=s,stdout=subprocess.PIPE,stderr=subprocess.STDOUT,text=True)
prefix=r/('storage-terminal-freeze-'+stamp);prefix.with_suffix('.log').write_text(p.stdout)
files=['validate_storage_terminal.py','test_storage_terminal.py','validate_terminal_d2h.py','validate_capacity.py','validate_mixed_capacity.py']
report=dict(utc=stamp,command=command,exit_code=p.returncode,gpu_actions=False,files={f:hashlib.sha256((s/f).read_bytes()).hexdigest() for f in files})
prefix.with_suffix('.json').write_text(json.dumps(report,indent=2)+'\n');print(json.dumps(report));raise SystemExit(p.returncode)
