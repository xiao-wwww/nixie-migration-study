"""Read one existing run, create a separate forensic storage report."""
import json,sys
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'scripts'))
from validate_app_storage import validate_folder
folder=Path(sys.argv[1]);report=validate_folder(folder)
out=folder/'application-storage-validation-forensic.json'
with out.open('x') as f:json.dump(report,f,indent=2);f.write('\n')
print(json.dumps(dict(status=report['status'],errors=report['errors'],missing_requirements=report['missing_requirements'],
    attributed_operations=report['state_attributed_operations'],
    applications={pid:{category:dict(names=len(v['names']),fully_bidirectional_names=len(v['fully_bidirectional_names']))
                      for category,v in app['requirements'].items()} for pid,app in report['applications'].items()},
    report=str(out))))
