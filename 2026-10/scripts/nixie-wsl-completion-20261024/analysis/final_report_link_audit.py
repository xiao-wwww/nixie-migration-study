"""Verify local targets in the final root report without editing any input."""
import hashlib
import json
import re
from pathlib import Path

root = Path(__file__).resolve().parents[1]
report = root/'README.md'
links = re.findall(r'\[[^\]]*\]\(([^)]+)\)', report.read_text(encoding='utf-8'))
local = [link for link in links if '://' not in link and not link.startswith('#')]
rows = [dict(target=link, exists=(root/link.split('#')[0]).exists()) for link in local]
value = dict(status='PASS' if all(row['exists'] for row in rows) else 'FAIL',
             report_sha256=hashlib.sha256(report.read_bytes()).hexdigest(), links=rows)
with (root/'review'/'final-report-link-audit.json').open('x') as output:
    json.dump(value, output, indent=2)
print(json.dumps(value))
raise SystemExit(0 if value['status'] == 'PASS' else 1)
