"""Reconstruct the three-test v2 delta and verify the original frozen digest."""
import hashlib,json
from pathlib import Path
p=Path(__file__).parent.parent
s=(p/'scripts/test_validate_backend_order.py').read_text()
s=s.replace("        self.check(x,'UNMEASURED')\n        self.check(x+[e('shm_ready_publish'", "        self.check(x)\n        self.check(x+[e('shm_ready_publish'")
s=''.join(line for line in s.splitlines(True) if not any(name in line for name in
    ['def test_reservation_only_is_not_coverage','def test_unpublished_success_is_not_complete','def test_unconsumed_valid_resident_is_not_consumer_coverage']))
expected=json.loads((p/'scripts-history/backend-order/v1-freeze.json').read_text())['files']['test_validate_backend_order.py']
actual=hashlib.sha256(s.encode()).hexdigest();assert actual==expected,(actual,expected)
(p/'scripts-history/backend-order/v1-test_validate_backend_order.py').write_text(s)
print(actual)
