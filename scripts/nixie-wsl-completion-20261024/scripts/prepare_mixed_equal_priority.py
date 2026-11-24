"""Create the isolated diagnostic copy; this utility performs no experiment."""
import difflib
import hashlib
from pathlib import Path

BASE_SHA256 = '22a0bc76c9ee9ad26028c007793ada5ae76237a4f401465b85ba28953bd8c847'
REPLACEMENTS = (
    (b'Bounded mixed real-state cohort. Import is CPU-only; daemon is never started here.',
     b'Attribution-only equal-priority control; not a formal performance cohort. Original runner stays frozen. Import is CPU-only; daemon is never started here.'),
    (b"priority_intent=dict(llm='interactive', train0='batch', train1='batch')",
     b"priority_intent=dict(llm='interactive', train0='interactive', train1='interactive')"),
    (b"set_priority(job,req['pid'],'batch')", b"set_priority(job,req['pid'],'interactive')"),
)

def expected_copy(original):
    if hashlib.sha256(original).hexdigest() != BASE_SHA256:
        raise ValueError('Frozen original differs from approved source')
    updated = original
    for old, new in REPLACEMENTS:
        if updated.count(old) != 1:
            raise ValueError('Replacement is not unique')
        updated = updated.replace(old, new)
    return updated

def main():
    here = Path(__file__).parent
    src = here / 'run_mixed_capacity.py'
    dst = here / 'run_mixed_equal_priority.py'
    original = src.read_bytes()
    updated = expected_copy(original)
    with dst.open('xb') as stream:
        stream.write(updated)
    diff = ''.join(difflib.unified_diff(original.decode().splitlines(keepends=True),
        updated.decode().splitlines(keepends=True), fromfile='run_mixed_capacity.py',
        tofile='run_mixed_equal_priority.py'))
    with (here.parent / 'review' / 'mixed-equal-priority-runner.patch').open('x', newline='') as stream:
        stream.write(diff)
    print(hashlib.sha256(updated).hexdigest())

if __name__ == '__main__':
    main()
