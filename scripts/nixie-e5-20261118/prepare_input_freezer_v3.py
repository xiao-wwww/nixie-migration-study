"""Create an explicitly parameterized successor; preserve the executed v2."""
from pathlib import Path
import ast
import hashlib
import json

HERE = Path(__file__).resolve().parent
source = HERE / 'freeze_cohort_inputs_v2.py'
target = HERE / 'freeze_cohort_inputs_v3.py'
text = source.read_text(encoding='utf-8-sig')
before = "    p.add_argument('--controller',type=Path,required=True)"
after = before + "\n    for name in ('worker','role-checker','native-checker'):p.add_argument('--'+name,type=Path,required=True)"
assert text.count(before) == 1
text = text.replace(before, after)
before = "scripts=dict(worker=HERE/'e5_app_worker.py',controller=args.controller.resolve(),role_checker=HERE/'e5_role_audit.py',native_checker=HERE/'e5_native_audit.py')"
after = "scripts=dict(worker=args.worker.resolve(),controller=args.controller.resolve(),role_checker=args.role_checker.resolve(),native_checker=args.native_checker.resolve())"
assert text.count(before) == 1
text = text.replace(before, after)
ast.parse(text)
with target.open('x', encoding='utf-8', newline='\n') as stream:
    stream.write(text)
print(json.dumps({'created':str(target), 'sha256':hashlib.sha256(target.read_bytes()).hexdigest(),
                  'scope':'Only explicit script paths; all source/build/reference/forward-library/preload checks retained.'}))
