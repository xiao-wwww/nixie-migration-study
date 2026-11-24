"""Preserve CPU checker regression output and exact validator/test hashes."""
import hashlib,json,subprocess,sys,time
from pathlib import Path
scripts=Path(__file__).parent;review=scripts.parent/'review'
cmd=[sys.executable,'-m','unittest','discover','-s',str(scripts),'-p','test_validate_backend_order.py','-v']
r=subprocess.run(cmd,stdout=subprocess.PIPE,stderr=subprocess.STDOUT,text=True)
(review/'backend-order-cpu-tests.log').write_text(r.stdout)
result=dict(timestamp_ns=time.time_ns(),command=cmd,exit_code=r.returncode,gpu_actions=False,
    files={name:hashlib.sha256((scripts/name).read_bytes()).hexdigest() for name in ['validate_backend_order.py','test_validate_backend_order.py']})
(review/'backend-order-validator-freeze.json').write_text(json.dumps(result,indent=2)+'\n');print(json.dumps(result));raise SystemExit(r.returncode)
