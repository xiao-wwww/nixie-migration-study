"""Offline, append-only independent gate for a captured capacity run."""
import argparse,json
from pathlib import Path
from validate_capacity import validate
from backend_order_gate import run
p=argparse.ArgumentParser();p.add_argument('folder',type=Path);p.add_argument('--solo-root',type=Path,required=True)
a=p.parse_args()
capacity=validate(a.folder,a.solo_root,require_migration=True,min_accuracy=.8)
backend=run(a.folder)
for name,report in [('independent-capacity-validation.json',capacity),('backend-order-gate.json',backend)]:
    with (a.folder/name).open('x') as f:json.dump(report,f,indent=2);f.write('\n')
terminal=capacity.get('protocol',{}).get('terminal_migration_audit',{})
print(json.dumps(dict(capacity_status=capacity['status'],capacity_errors=capacity.get('errors'),
    backend_status=backend['status'],backend_errors=backend.get('report',{}).get('issues'),
    backend_unknown=backend.get('report',{}).get('unmeasured_reasons'),
    terminal_status=terminal.get('status'),terminal_counts=terminal.get('counts'),
    strict_protocol_status=capacity.get('protocol',{}).get('strict_report',{}).get('status'))))
raise SystemExit(0 if capacity['status']=='PASS' and backend['gate_pass'] else 1)
