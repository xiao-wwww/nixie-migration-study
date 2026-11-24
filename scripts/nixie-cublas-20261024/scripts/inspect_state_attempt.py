import json
import launcher as h
from run_cublas import numerical_checks
from run_migration_apps import baseline
from validate_app_storage import validate_folder
d=h.ROOT/'real-app-runs/20261024-021317-864422-nixie-seed20-pressure100'
r=json.loads((d/'results.json').read_text())
out=h.ROOT/'analysis';out.mkdir(exist_ok=True)
numerical=numerical_checks(baseline(20),(d,r));storage=validate_folder(d)
h.save_json(out/'first-full-state-attempt-numerical.json',numerical)
h.save_json(out/'first-full-state-attempt-storage.json',storage)
h.mirror(out)
print(json.dumps(dict(original_run_status=r['status'],numerical=numerical['status'],storage=storage['status'],
    calls=r['call_validation']['status'],protocol=r['protocol_validation']['status'],errors=r['errors'])),flush=True)
