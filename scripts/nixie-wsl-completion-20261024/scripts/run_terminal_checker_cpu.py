"""Freeze independent terminal/backend CPU evidence without GPU operations."""
import hashlib,json,subprocess,sys,time
from pathlib import Path
s=Path(__file__).parent;r=s.parent/'review'
tests=['test_validate_terminal_d2h','test_backend_order_gate','test_validate_backend_order',
       'test_real_app_protocol_adapter','test_validate_capacity']
command=[sys.executable,'-m','unittest',*tests,'-v']
process=subprocess.run(command,cwd=s,stdout=subprocess.PIPE,stderr=subprocess.STDOUT,text=True)
stamp=time.strftime('%Y%m%d-%H%M%S',time.gmtime());prefix=r/('terminal-backend-freeze-'+stamp)
prefix.with_suffix('.log').write_text(process.stdout)
files=['validate_terminal_d2h.py','test_validate_terminal_d2h.py','backend_order_gate.py','test_backend_order_gate.py',
       'validate_backend_order.py','test_validate_backend_order.py','validate_capacity.py','validate_mixed_capacity.py']
report=dict(utc=stamp,command=command,exit_code=process.returncode,gpu_actions=False,
    files={f:hashlib.sha256((s/f).read_bytes()).hexdigest() for f in files},log=str(prefix.with_suffix('.log')))
prefix.with_suffix('.json').write_text(json.dumps(report,indent=2)+'\n')
print(json.dumps(report));raise SystemExit(process.returncode)
